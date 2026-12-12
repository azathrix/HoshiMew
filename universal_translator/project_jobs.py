import json
import threading
import time
import uuid

from . import atlas_labels, auto_translate, image_entries, image_pipeline, image_sheet, model_center, workflow
from . import project_ai as ai
from . import project_formats as fmt
from .image_matte import ImageQualityError
from .project import VIEW
from .project_apply import deploy
from .project_build import build
from .project_exchange import export_results
from .project_import import import_workspace

OP_NAMES = {
    'workflow': '一键汉化',
    'scan': '扫描游戏资源',
    'terms': 'AI 提取术语',
    'prepare': '更新并补译 · 准备',
    'import': '导入旧翻译成果',
    'build': '构建汉化包',
    'apply': '构建并应用',
    'recover': '还原游戏原件',
    'export': '导出翻译成果',
}

CONTROL_STATES = {
    'pause': ({'queued', 'running'}, 'paused'),
    'resume': ({'paused'}, 'queued'),
    'cancel': ({'queued', 'running', 'paused', 'failed', 'partial'}, 'cancelled'),
    'retry': ({'failed', 'partial'}, 'queued'),
    'delete': ({'queued', 'running', 'paused', 'failed', 'partial', 'done', 'cancelled'}, 'cancelled'),
}


class Activity:
    """Publish live work without opening a competing SQLite write transaction."""

    def __init__(self, p, row):
        self.project = p
        self.id = row['id']
        self.saved = json.loads(row['progress'])
        self.progress = dict(self.saved)
        self.request = ''
        self.remove = False
        self.finalizing = False

    def __call__(self, **changes):
        with self.project.task_lock:
            if self.request or self.project.stopping.is_set():
                raise InterruptedError()
            self.progress.update(changes)

    def checkpoint(self, db):
        db.execute(
            'UPDATE operations SET progress=? WHERE job=?',
            (json.dumps(self.progress, ensure_ascii=False), self.id),
        )


def enqueue_operation(p, kind, source=''):
    with p.db() as db:
        lookup = (
            'SELECT job FROM operations JOIN jobs ON jobs.id=job WHERE kind=? AND source=? '
            "AND state IN ('queued','running','paused')"
        )
        existing = db.execute(lookup, (kind, source)).fetchone()
        if existing:
            return existing[0]
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute(lookup, (kind, source)).fetchone()
        if existing:
            return existing[0]
        jid = db.execute("INSERT INTO jobs(name,state) VALUES (?,'queued')", (OP_NAMES[kind],)).lastrowid
        db.execute('INSERT INTO operations(job,kind,source) VALUES (?,?,?)', (jid, kind, source))
    p.event.set()
    return jid


def delivery_operation(p, row, activity):
    kind = row['kind']
    if kind == 'recover':
        activity(current='核对应用记录并还原原件', done=0, total=1, target=row['source'])
        with p.task_lock:
            activity()
            activity.finalizing = True
        result = deploy(p, row['source'])
        activity.progress.update(done=1)
        return result
    name = activity.saved.get('buildName')
    if not name:
        name = f'job-{row["id"]}-{uuid.uuid4().hex[:8]}'
        activity(buildName=name)
        with p.db() as db:
            activity.checkpoint(db)
    output = p.root / 'builds' / name
    if not output.is_dir():
        build(p, activity, name)
    p.last_output = str(output)
    with p.db() as db:
        db.execute("INSERT OR REPLACE INTO config VALUES ('lastBuild',?)", (name,))
        activity.progress['output'] = str(output)
        activity.checkpoint(db)
    if kind == 'build':
        return '构建完成 · ' + str(output)
    with p.task_lock:
        activity(current='核对目标与原件备份，正在应用', target=row['source'])
        activity.finalizing = True
    result = deploy(p, row['source'], output)
    with p.db() as db:
        db.execute("INSERT OR REPLACE INTO config VALUES ('lastApplyTarget',?)", (row['source'],))
    return result


def run_operation(p, row, activity):
    state, error = 'done', ''
    try:
        if row['kind'] == 'workflow':
            result = workflow.run(p, row, activity)
        elif row['kind'] == 'scan':
            result = p.scan(activity)
        elif row['kind'] == 'terms':
            result = model_center.extract_terms(p, activity)
        elif row['kind'] == 'prepare':
            result = auto_translate.prepare(p, row['source'], activity)
        elif row['kind'] == 'export':
            result = export_results(p, row['source'], activity)
        elif row['kind'] == 'import':
            result = import_workspace(p, row['source'], activity)
            with p.db() as db:
                db.execute("INSERT OR REPLACE INTO config VALUES ('legacySource',?)", (row['source'],))
        else:
            result = delivery_operation(p, row, activity)
        p.message = result
        activity.progress['current'] = result
    except InterruptedError:
        state = activity.request or 'queued'
    except workflow.Blocked as exc:
        state, error = 'partial', str(exc)
    except Exception as exc:
        state, error = 'failed', str(exc)
    finally:
        with p.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if state == 'done' or row['kind'] in {'build', 'apply', 'recover'}:
                activity.checkpoint(db)
            with p.task_lock:
                if activity.remove:
                    db.execute('INSERT OR IGNORE INTO archived_jobs VALUES (?)', (activity.id,))
                db.execute('UPDATE jobs SET state=?,error=? WHERE id=?', (state, error, activity.id))
                db.commit()
                p.activity = None
                p.operation = ''
                p.last_error = error
                if state != 'done':
                    p.message = (
                        OP_NAMES[row['kind']]
                        + {
                            'paused': '已暂停',
                            'cancelled': '已取消',
                            'failed': '失败',
                            'partial': '部分失败',
                            'queued': '待继续',
                        }[state]
                    )


def start(project):
    with project.db() as db:
        db.execute("UPDATE jobs SET state='queued' WHERE state='running'")
    project.worker = threading.Thread(target=loop, args=(project,), daemon=True)
    project.worker.start()


def queue_candidates(p, data):
    where, args = p.predicate(data)
    if 'kinds' in data:
        kinds = data['kinds']
        if not isinstance(kinds, list) or any(k not in ('text', 'image') for k in kinds):
            raise ValueError('无效的翻译类型')
        readers = [name for name, reader in fmt.READERS.items() if reader.kind in kinds]
        where += ' AND a.reader IN (SELECT value FROM json_each(?))'
        args.append(json.dumps(readers))
    if 'within' in data:
        where += ' AND e.id IN (SELECT value FROM json_each(?))'
        args.append(json.dumps(data['within']))
    ids = data.get('ids', [])
    if 'ids' in data:
        if not isinstance(ids, list) or not ids or len(ids) > 2000 or any(type(i) is not int for i in ids):
            raise ValueError('一次可点选最多 2000 条；自动补译可处理整个工程')
        where += ' AND e.id IN (' + ','.join('?' for _ in ids) + ')'
        args.extend(ids)
    else:
        where += " AND e.status IN ('missing','changed')"
    where += """ AND NOT EXISTS (SELECT 1 FROM work w JOIN jobs j ON j.id=w.job
                   WHERE w.entry=e.id AND w.rev=e.rev AND w.state='pending'
                   AND j.state NOT IN ('cancelled','done'))"""
    if data.get('ocrOnly'):
        where += " AND a.reader='png' AND e.slot='image' AND e.target='' AND e.status IN ('missing','changed','no_text')"
    return VIEW + where, args


def queue_counts(db, query, args):
    counts = {'text': 0, 'image': 0}
    for reader, count in db.execute('SELECT a.reader,count(*)' + query + ' GROUP BY a.reader', args):
        counts[fmt.READERS[reader].kind] += count
    return counts


def preview(p, data):
    with p.db() as db:
        return queue_counts(db, *queue_candidates(p, data))


def enqueue(p, data):
    query, args = queue_candidates(p, data)
    ids = data.get('ids')
    created = 0
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if 'expected' in data and queue_counts(db, query, args) != data['expected']:
            raise ValueError('待提交数量已变化，请重新核对本次范围')
        for image, label in [(False, '文本翻译'), (True, '图片翻译')]:
            if data.get('ocrOnly'):
                label = '图片识字'
            name = label + ' · ' + (data.get('group') or ('选中条目' if ids else '工程'))
            jid = db.execute(
                "INSERT INTO jobs(name,state,force) VALUES (?,'queued',?)", (name, int(bool(ids)))
            ).lastrowid
            readers = [key for key, r in fmt.READERS.items() if (r.kind == 'image') == image]
            db.execute(
                'INSERT INTO work(job,entry,rev) SELECT ?,e.id,e.rev'
                + query
                + (' AND a.reader IN (' + ','.join('?' for _ in readers) + ')'),
                [jid, *args, *readers],
            )
            count = db.execute('SELECT changes()').fetchone()[0]
            if count:
                created += count
            else:
                db.execute('DELETE FROM jobs WHERE id=?', (jid,))
    p.event.set()
    return created


def archive(p, state):
    states = ('done', 'cancelled') if not state else (state,)
    if any(s not in ('done', 'cancelled') for s in states):
        raise ValueError('仅可清除已完成和已取消的历史记录')
    with p.db() as db:
        return db.execute(
            'INSERT OR IGNORE INTO archived_jobs SELECT id FROM jobs WHERE state IN ('
            + ','.join('?' for _ in states)
            + ')',
            states,
        ).rowcount


def jobs(p, state='', limit=40, jid=None):
    limit = max(1, min(500, int(limit)))
    condition = ' AND j.state=?' if state else ''
    args = [state] if state else []
    if jid is not None:
        condition += ' AND j.id=?'
        args.append(jid)
    with p.db() as db:
        rows = [
            dict(r)
            for r in db.execute(
                'SELECT j.*,o.kind,o.progress FROM jobs j LEFT JOIN operations o ON j.id=o.job '
                'WHERE NOT EXISTS (SELECT 1 FROM archived_jobs h WHERE h.job=j.id)'
                + condition
                + " ORDER BY (j.state='running') DESC,(j.state='queued') DESC,(j.state='paused') DESC,j.id DESC LIMIT ?",
                [*args, limit],
            )
        ]
        usage = {
            r['job']: dict(r)
            for r in db.execute(
                'SELECT * FROM job_usage WHERE job IN (SELECT value FROM json_each(?))',
                (json.dumps([r['id'] for r in rows]),),
            )
        }
        for row in rows:
            if row['id'] in usage:
                row['usage'] = usage[row['id']]
            row['actions'] = [
                action for action, (states, _) in CONTROL_STATES.items() if row['state'] in states
            ]
            if row['kind']:
                progress = json.loads(row['progress'])
                with p.task_lock:
                    active = p.activity
                    if active and active.id == row['id']:
                        progress = dict(active.progress)
                        row['finalizing'] = active.finalizing
                        if active.request or active.finalizing:
                            row['actions'] = []
                        if active.request:
                            row['stopping'] = True
                            progress['current'] = '正在停止并移除…' if active.remove else '正在保存进度…'
                if progress.get('step')=='confirm' and 'resume' in row['actions']:
                    row['actions'].remove('resume')
                progress.pop('sample', None)
                row.update(
                    progress=progress,
                    counts={'done': progress.get('done', 0)},
                    total=progress.get('total', 0),
                )
                continue
            counts = dict(
                db.execute('SELECT state,count(*) FROM work WHERE job=? GROUP BY state', (row['id'],))
            )
            stage = p.translation_stage
            if row['state'] == 'running' and stage and stage[0] == row['id']:
                row['stage'] = stage[1]
                row['seconds'] = int(time.monotonic() - stage[2])
            row['counts'] = counts
            row['total'] = sum(counts.values())
            if row['name'].startswith('图片识字 · '):
                row['withoutText'] = db.execute(
                    "SELECT count(*) FROM atlas_work WHERE job=? AND json_extract(data,'$.kind')='none'",
                    (row['id'],)
                ).fetchone()[0]
            if row['total'] == 1:
                image = db.execute(
                    """SELECT e.id,a.path,e.slot,e.status,e.active AND a.active AS active,
                       e.rev=w.rev+1 AND w.state='done' AND e.target!='' AS translated
                       FROM work w JOIN entries e ON e.id=w.entry JOIN assets a ON e.asset=a.id
                       WHERE w.job=? AND a.reader='png'""", (row['id'],)
                ).fetchone()
                if image:
                    row['image'] = dict(image)
    return rows


def control_many(p, ids, action):
    if action not in CONTROL_STATES:
        raise ValueError('未知任务操作')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 500 or any(type(i) is not int or i <= 0 for i in ids):
        raise ValueError('一次请选择 1 到 500 项任务')
    remaining = dict.fromkeys(ids)
    changed, skipped = [], {}
    states, target = CONTROL_STATES[action]

    def signal_active():
        with p.task_lock:
            active = p.activity
            if not active or active.id not in remaining:
                return
            jid = active.id
            del remaining[jid]
            if active.finalizing:
                skipped[jid] = '正在写入游戏目录，请等待本次应用或还原完成'
            elif active.request:
                skipped[jid] = '正在保存任务进度'
            elif action not in ('pause', 'cancel', 'delete'):
                skipped[jid] = '此操作不适用于当前状态'
            else:
                active.request = target
                active.remove = action == 'delete'
                changed.append(jid)

    # The scanner can hold a write transaction until its next cancellation checkpoint.
    signal_active()
    if remaining:
        with p.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # A different operation may have been claimed while waiting for SQLite.
            signal_active()
            for jid in remaining:
                row = db.execute(
                    'SELECT state FROM jobs WHERE id=? AND NOT EXISTS '
                    '(SELECT 1 FROM archived_jobs WHERE job=jobs.id)',
                    (jid,),
                ).fetchone()
                if not row or row[0] not in states:
                    skipped[jid] = '任务已移除或此操作不适用于当前状态'
                    continue
                if action=='resume' and db.execute(
                    "SELECT 1 FROM operations WHERE job=? AND kind='workflow' AND json_extract(progress,'$.step')='confirm'",
                    (jid,)
                ).fetchone():
                    skipped[jid]='请先确认自动汉化的范围'
                    continue
                if action == 'retry':
                    # A broken response can leave the rest of a large batch marked as
                    # individual omissions. Regroup those pending rows on explicit retry.
                    if db.execute(
                        'SELECT 1 FROM invalid_batches WHERE job=? AND consecutive>=2', (jid,)
                    ).fetchone():
                        db.execute("UPDATE work SET error='' WHERE job=? AND state='pending' AND error!=''", (jid,))
                    db.execute('DELETE FROM invalid_batches WHERE job=?', (jid,))
                    # Old versions checkpointed even terminal RGB results. A known
                    # flattened result cannot regain alpha by querying its ID again.
                    db.execute(
                        """UPDATE work SET state='pending',error='',
                               remote=CASE WHEN error LIKE '译图丢失了原图透明背景%' THEN '' ELSE remote END
                               WHERE job=? AND state='failed'""",
                        (jid,),
                    )
                if action in ('cancel','delete'):
                    db.execute('DELETE FROM proof_cache WHERE job=?',(jid,))
                if action == 'delete':
                    db.execute('INSERT INTO archived_jobs VALUES (?)', (jid,))
                if action != 'delete' or row[0] not in ('done', 'cancelled'):
                    db.execute("UPDATE jobs SET state=?,error='' WHERE id=?", (target, jid))
                changed.append(jid)
    p.event.set()
    return {'changed': changed, 'skipped': skipped}


def control(p, jid, action):
    result = control_many(p, [jid], action)
    if result['skipped']:
        raise ValueError(result['skipped'][jid])


def perform(p, jid):
    cfg = p.settings()
    with model_center.session(p, jid, cfg) as ctx:
        perform_batch(p, jid, cfg, ctx)


def perform_batch(p, jid, cfg, ctx):
    options = auto_translate.policy(cfg)
    options['batchSize'] = min(options['batchSize'], ctx.text_limit * ctx.options['parallel'])
    activity = getattr(ctx, 'activity', None)
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        job = db.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not job or job['state'] not in ('running', 'queued'):
            return
        db.execute("UPDATE jobs SET state='running' WHERE id=?", (jid,))
        batch = db.execute(
            """SELECT e.*,a.grp,a.path,a.reader,a.active AS present,w.rev AS wanted,w.remote,w.remote_profile,w.error AS last_error
                   FROM work w JOIN entries e ON e.id=w.entry JOIN assets a ON a.id=e.asset
                   WHERE w.job=? AND w.state='pending' ORDER BY w.entry LIMIT ?""",
            (jid, 1 if job['name'].startswith('图片') else options['batchSize']),
        ).fetchall()
        if not batch:
            if not activity:
                finish(db, jid)
            return
        if fmt.READERS[batch[0]['reader']].kind == 'image':
            batch = batch[:1]
        else:
            batch = auto_translate.text_batch(batch, options)
        stale = [r for r in batch if not r['present'] or not r['active'] or r['rev'] != r['wanted']]
        for row in stale:
            db.execute("UPDATE work SET state='stale' WHERE job=? AND entry=?", (jid, row['id']))
        batch = [r for r in batch if r not in stale]
    if not batch:
        return (len(stale), '') if activity else None

    kind = fmt.READERS[batch[0]['reader']].kind
    started = time.monotonic()

    def stage(message):
        p.translation_stage = (jid, message, started)
        if activity:
            activity(current=message, resource=batch[0]['path'])

    stage('准备模型请求')

    def halted():
        if p.stopping.is_set():
            return True
        if activity:
            return bool(activity.request)
        with p.db() as conn:
            return conn.execute('SELECT state FROM jobs WHERE id=?', (jid,)).fetchone()[0] != 'running'

    ctx.stage = stage
    ctx.stop = halted
    cache_hits = 0
    failures = {}
    invalid_batch = False
    try:
        info = json.loads(cfg.get(kind, '{}'))
        reflow = job['name'] == '图片排版 · 文字更新'
        screen = kind == 'image' and job['name'].startswith('图片识字 · ')
        if kind == 'image' and not info.get('model') and not reflow and not screen:
            raise ValueError(
                '请先在模型设置中配置' + ('图片' if kind == 'image' else '文本') + '模型，然后重试'
            )
        key = p.credentials.get(kind, info.get('address', '')) if info.get('address') else ''
        ctx.reader = 'png' if kind=='image' else batch[0]['reader']
        terms = getattr(ctx,'terms',None)
        if terms is None:
            terms=p.terms()
        glossary = ctx.glossary if hasattr(ctx,'glossary') else {t['source']: t['target'] for t in terms}
        if activity and ctx.candidates:
            # Suggestions can guide the model but may not override a reviewed response.
            hints = [t for t in ctx.candidates if t['source'] not in glossary]
            if kind == 'text':
                terms=terms+hints
            elif hints:
                info = {**info, 'suggestions': hints}
        if screen:
            row = batch[0]
            plan = image_pipeline.screen(p, cfg, info, row, halted, stage, bool(job['force']))
            values = {str(row['id']): ''}
        elif kind == 'image':
            row = batch[0]
            profile = json.dumps({k: v for k, v in info.items() if k != 'suggestions'}, sort_keys=True)

            def checkpoint(remote):
                with p.db() as conn:
                    conn.execute(
                        'UPDATE work SET remote=?,remote_profile=? WHERE job=? AND entry=?',
                        (remote, profile, jid, row['id']),
                    )

            if row['remote'] and row['remote_profile'] != profile:
                raise ValueError('此图片有未完成的远端任务，请恢复原模型配置后续查，或取消后新建任务')
            source = p.blob(row['source']).read_bytes()
            args = info, key, source, row['path'], terms, row['remote'], checkpoint, halted, stage
            out = None
            plan = {}
            smart = row['reader'] == 'png' and row['slot'] == 'image' and image_pipeline.enabled(cfg, info)
            if reflow:
                smart = True
            if smart or info.get('atlas'):
                with p.db() as db:
                    saved = db.execute(
                        'SELECT data FROM atlas_work WHERE job=? AND entry=?', (jid, row['id'])
                    ).fetchone()

                def save_plan(plan, complete_page=False):
                    with p.db() as conn:
                        conn.execute(
                            'INSERT OR REPLACE INTO atlas_work VALUES (?,?,?)',
                            (jid, row['id'], json.dumps(plan, ensure_ascii=False)),
                        )
                        if complete_page:
                            conn.execute(
                                "UPDATE work SET remote='' WHERE job=? AND entry=?", (jid, row['id'])
                            )

                if saved or not row['remote']:
                    plan = json.loads(saved[0]) if saved else {}
                    local = (
                        image_pipeline.recompose_buttons(p, row, source, stage)
                        if reflow and not row['remote']
                        else None
                    )
                    if local:
                        out, plan = local
                        save_plan(plan)
                    elif not info.get('model'):
                        raise ValueError('这张图片需要调用图片模型排版，请先配置')
                    elif plan.get('smart', smart and not saved):
                        if smart and not reflow:
                            resuming_sheet = bool(plan.get('sheet') and row['remote'])
                            image_sheet.prepare(p, cfg, job, row, info, key, terms, plan, checkpoint, halted, stage)
                            if resuming_sheet and plan.get('sheetDone'):
                                args = info, key, source, row['path'], terms, '', checkpoint, halted, stage
                        custom = image_entries.overrides(p, row['id'])
                        out = image_pipeline.run(
                            p, cfg, *args, plan, save_plan, custom=custom, force=bool(job['force'])
                        )
                    else:
                        out = atlas_labels.run(p, cfg, *args, plan, save_plan)
                        if out:
                            plan.update(kind='buttons', count=len(set(plan['names'])), quality='字形回读完成')
                            save_plan(plan)
            if out is None:
                out = ai.translate_image(*args)
            cache_hits = int(bool(plan.get('cached')))
            values = {str(row['id']): '' if plan.get('kind') == 'none' else p.put(out)}
        else:
            from .text_batches import TermIndex, group_rows

            with p.db() as db:
                values, groups, hits = group_rows(db, batch, glossary, job['force'], options, cfg['sourceLanguage'])
                context = auto_translate.references(db, [g[0] for g in groups.values()]) if groups else []
            if groups:
                if not info.get('model'):
                    raise ValueError('请先配置文本翻译引擎和模型，然后重试')
                first = [g[0] for g in groups.values()]
                corpus = '\n'.join(r['source'] for r in first)
                if activity and len(terms) > 500:
                    if not hasattr(ctx, 'term_index'):
                        ctx.term_index = TermIndex(terms)
                    matched = ctx.term_index.match(corpus)
                else:
                    matched = auto_translate.glossary_for(terms, corpus)
                body = {
                    'batchId': uuid.uuid4().hex,
                    'compact': options['compact'] and not first[0]['last_error'],
                    'game': cfg['game'],
                    'sourceLanguage': cfg['sourceLanguage'],
                    'targetLanguage': 'zh-Hans',
                    'glossary': matched,
                    'style': options['guide'],
                    'referenceOnly': context,
                    'entries': [
                        {
                            'id': str(r['id']),
                            'source': r['source'],
                            **({'repair': r['last_error']} if r['last_error'] else {}),
                            'context': r['path'] + ' · ' + r['slot'],
                            'protected': fmt.protected(r['reader'], r['source']),
                        }
                        for r in first
                    ],
                }
                stage(
                    ('漏项补救 · ' if first[0]['last_error'] else '') + f'等待文本模型返回 · {len(first)} 条'
                )
                try:
                    if (
                        len(first) == 1 and first[0]['reader'] in ('ldt','ftb','ftb-lang')
                        and first[0]['last_error']
                        and auto_translate.LINE_END.search(first[0]['source'])
                    ):
                        translated = auto_translate.repair_lines(info, key, body, first[0]['reader'])
                    else:
                        translated, failures = model_center.split_translate(
                            info, key, body, ctx.options['parallel']
                        )
                except ai.BatchFormatError:
                    if first[0]['last_error']:
                        raise
                    translated = {}
                invalid_batch = not failures
                for row in first:
                    value = translated.get(str(row['id']))
                    if row['reader'] in ('ldt', 'ftb', 'ftb-lang', 'lang'):
                        value = auto_translate.restore_breaks(row['source'], value)
                    try:
                        fmt.validate_ai(row['reader'], row['source'], value, cfg['sourceLanguage'])
                    except ValueError:
                        continue
                    invalid_batch = False
                    break
                for group in groups.values():
                    for row in group:
                        if row is not group[0]:
                            hits.add(str(row['id']))
                        values[str(row['id'])] = translated.get(str(group[0]['id']))
                        if str(group[0]['id']) in failures:
                            failures[str(row['id'])] = failures[str(group[0]['id'])]
    except InterruptedError:
        if activity:
            raise
        return
    except Exception as exc:
        if activity:
            activity()
        with p.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT state FROM jobs WHERE id=?', (jid,)).fetchone()[0] != 'running':
                return
            reason = str(exc)
            if (
                kind == 'image'
                and db.execute(
                    "SELECT 1 FROM work WHERE job=? AND entry=? AND remote!=''", (jid, batch[0]['id'])
                ).fetchone()
            ):
                reason += ' · 已保留远端任务，重试将继续查询'
            db.executemany(
                "UPDATE work SET state='failed',error=? WHERE job=? AND entry=?",
                [(reason, jid, r['id']) for r in batch],
            )
            if activity:
                # Only individual quality/format failures can safely be skipped.
                stop = not isinstance(exc, (ImageQualityError, ai.BatchFormatError))
                return len(batch) + len(stale), reason if stop else ''
            if not (
                kind == 'image'
                and isinstance(exc, ImageQualityError)
                and db.execute(
                    "SELECT 1 FROM work WHERE job=? AND state='pending' LIMIT 1", (jid,)
                ).fetchone()
            ):
                finish(db, jid, reason)
        return

    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        state = db.execute('SELECT state FROM jobs WHERE id=?', (jid,)).fetchone()[0]
        if activity and activity.request=='cancelled':
            raise InterruptedError()
        if state == 'cancelled':
            return
        if invalid_batch:
            db.execute("""INSERT INTO invalid_batches VALUES (?,1) ON CONFLICT(job)
                        DO UPDATE SET consecutive=consecutive+1""", (jid,))
            if db.execute("SELECT consecutive FROM invalid_batches WHERE job=?", (jid,)).fetchone()[0] >= 2:
                reason = '连续两批没有有效译文，已停止调用。请试译文本或关闭精简请求，再重试未完成项。'
                failures.update({str(row['id']): reason for group in groups.values() for row in group})
        elif kind == 'text' and groups and not failures:
            db.execute('DELETE FROM invalid_batches WHERE job=?', (jid,))
        edited_labels = []
        processed=len(stale)
        for row in batch:
            val = values[str(row['id'])]
            if str(row['id']) in failures:
                if state != 'paused' and not p.stopping.is_set() and not (activity and activity.request):
                    processed += 1
                    db.execute(
                        "UPDATE work SET state='failed',error=? WHERE job=? AND entry=?",
                        (failures[str(row['id'])], jid, row['id']),
                    )
                continue
            try:
                if kind == 'text':
                    if row['reader'] in ('ldt','ftb','ftb-lang','lang'):
                        val = auto_translate.restore_breaks(row['source'], val)
                    fmt.validate_ai(row['reader'], row['source'], val, cfg['sourceLanguage'])
                status = 'draft' if val else 'no_text'
                if screen and plan['kind'] != 'none':
                    status = 'changed' if row['status'] == 'changed' else 'missing'
                written = db.execute(
                    """UPDATE entries SET target=?,status=?,rev=rev+1 WHERE id=? AND rev=?
                    AND active=1 AND asset IN (SELECT id FROM assets WHERE id=? AND active=1)""",
                    (val, status, row['id'], row['rev'], row['asset']),
                ).rowcount
                if written and screen:
                    note = json.dumps(plan, ensure_ascii=False)
                    db.execute('INSERT OR REPLACE INTO image_notes VALUES (?,?)', (row['id'], note))
                    db.execute('INSERT OR REPLACE INTO atlas_work VALUES (?,?,?)', (jid,row['id'],note))
                elif written and row['reader'] == 'png':
                    image_entries.publish(db, row['id'], plan)
                    image_pipeline.commit(db, plan)
                if written and row['reader'] == 'image-text' and val != row['target']:
                    edited_labels.append(row['id'])
                if written and kind == 'text' and str(row['id']) in hits:
                    cache_hits += 1
                result, err = ('done' if written else 'stale'), ''
            except ValueError as exc:
                result = 'pending' if kind == 'text' and not row['last_error'] else 'failed'
                err = str(exc)
            processed += int(result != 'pending')
            db.execute(
                'UPDATE work SET state=?,error=? WHERE job=? AND entry=?', (result, err, jid, row['id'])
            )

        db.execute(
            'UPDATE job_usage SET processed=processed+?,cached=cached+? WHERE job=?',
            (processed - len(stale), min(cache_hits, processed - len(stale)), jid),
        )
        if failures and not activity and state == 'running' and not p.stopping.is_set():
            finish(db, jid, next(iter(failures.values())))
        if edited_labels:
            image_entries.changed(db, edited_labels)
    if activity:
        return processed, next(iter(failures.values()), '')


def finish(db, jid, reason=''):
    counts = dict(db.execute('SELECT state,count(*) FROM work WHERE job=? GROUP BY state', (jid,)))
    if counts.get('failed'):
        state = 'partial' if counts.get('done') else 'failed'
        if not reason:
            reason = db.execute(
                "SELECT error FROM work WHERE job=? AND state='failed' LIMIT 1", (jid,)
            ).fetchone()[0]
    else:
        state = 'done'
    db.execute('UPDATE jobs SET state=?,error=? WHERE id=?', (state, reason, jid))


def loop(p):
    while not p.stopping.is_set():
        with p.db() as db:
            row = db.execute(
                "SELECT j.id,o.kind,o.source,o.progress FROM jobs j LEFT JOIN operations o ON o.job=j.id WHERE j.state IN ('queued','running') ORDER BY j.id LIMIT 1"
            ).fetchone()
        if row:
            try:
                if row['kind']:
                    with p.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        if p.operation:  # a build owns the project snapshot
                            claimed = False
                        else:
                            claimed = db.execute(
                                "UPDATE jobs SET state='running' WHERE id=? AND state IN ('queued','running')",
                                (row['id'],),
                            ).rowcount
                        if claimed:
                            activity = Activity(p, row)
                            with p.task_lock:
                                p.activity = activity
                                p.operation = OP_NAMES[row['kind']]
                                p.last_error = ''
                                db.commit()
                    if claimed:
                        run_operation(p, row, activity)
                    else:
                        p.stopping.wait(0.15)
                else:
                    perform(p, row['id'])
            except Exception as exc:
                with p.db() as db:
                    db.execute(
                        "UPDATE jobs SET state='failed',error=? WHERE id=? AND state='running'",
                        (str(exc), row['id']),
                    )
        else:
            p.event.wait(1)
            p.event.clear()
