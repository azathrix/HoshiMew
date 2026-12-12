"""An unattended localization run. One durable job owns every phase and its model budget."""

import hashlib
import json

from . import auto_translate, model_center, run_quality
from .project import VIEW


class Blocked(ValueError):
    """A recoverable problem stopped the run after some entries were saved."""


def signature(cfg):
    # A higher budget or a different endpoint must not silently inherit consent.
    keys = (
        'source',
        'game',
        'sourceLanguage',
        'legacySource',
        'review',
        'text',
        'image',
        'aiPolicy',
        'textPolicy',
    )
    payload = json.dumps([cfg.get(k) for k in keys], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def start(p, configure=False):
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("""SELECT j.id FROM jobs j JOIN operations o ON j.id=o.job
            WHERE o.kind='workflow' AND (j.state IN ('running','paused','queued')
              OR (j.state IN ('failed','partial') AND EXISTS (
                SELECT 1 FROM work w WHERE w.job=j.id AND w.state='pending'
              ))) ORDER BY j.id DESC LIMIT 1""").fetchone()
        if row:
            return row[0]
        jid = db.execute("INSERT INTO jobs(name,state) VALUES ('一键汉化','queued')").lastrowid
        db.execute(
            "INSERT INTO operations(job,kind,source,progress) VALUES (?,'workflow','',?)",
            (jid, json.dumps({'step': 'prepare', 'configure': bool(configure)})),
        )
    p.event.set()
    return jid


def choices(cfg, options, counts):
    kinds = options.get('kinds')
    if (
        not isinstance(kinds, list)
        or (not kinds and options.get('build') is not True)
        or any(k not in ('image', 'text') for k in kinds)
    ):
        raise ValueError('请选择需要处理的资源类型')
    for k in kinds:
        if not json.loads(cfg.get(k, '{}')).get('model'):
            raise ValueError('请先配置所选类型的模型')
    terms = options.get('terms') is True and 'text' in kinds
    roles = model_center.policy(cfg)['roles']
    if terms and not (cfg.get('text') or roles.get('terms')):
        raise ValueError('提取术语需要文本模型')
    return {
        'kinds': sorted(set(kinds)),
        'terms': terms,
        'proof': options.get('proof') is True or bool(roles.get('proof')),
        'reconnect': options.get('reconnect') is True,
        'build': options.get('build') is True,
        'limits': counts,
        'signature': signature(cfg),
    }


def reserve(db, p, jid, progress, plan):
    from .project_jobs import queue_candidates, queue_counts

    query, args = queue_candidates(p, {'kinds': plan['kinds']})
    amounts = queue_counts(db, query, args)
    if any(n > plan['limits'][k] for k, n in amounts.items()):
        raise ValueError('缺译数量增加，请重新确认翻译范围')
    db.execute('INSERT INTO work(job,entry,rev) SELECT ?,e.id,e.rev' + query, [jid, *args])
    if plan.get('refresh'):
        affected=run_quality.affected(db,cfg=p.settings(),terms=p.terms())
        if len(affected)!=plan['refresh'] or run_quality.digest(affected)!=plan['selection']:
            raise ValueError('受影响的草稿已变化，请重新确认范围')
        db.executemany('INSERT INTO work(job,entry,rev) VALUES (?,?,?)',((jid,e,r) for e,r in affected))
        amounts['text']+=len(affected)
    count = sum(amounts.values())
    step = 'terms' if amounts['text'] and plan['terms'] else 'translate'
    progress.update(plan=plan, step=step, scope=amounts, total=count, done=0, current='已锁定本次翻译范围')
    db.execute(
        'UPDATE operations SET progress=? WHERE job=?', (json.dumps(progress, ensure_ascii=False), jid)
    )


def preview(p, jid):
    from .project_jobs import queue_candidates,queue_counts

    cfg = p.settings()
    with p.db() as db:
        row = db.execute(
            """SELECT progress FROM operations JOIN jobs ON jobs.id=job
            WHERE job=? AND kind='workflow' AND state='paused'""",
            (jid,),
        ).fetchone()
    if not row or json.loads(row[0]).get('step') != 'confirm':
        raise ValueError('任务已不在等待确认状态')
    with p.db() as db:
        query,args=queue_candidates(p,{})
        counts=queue_counts(db,query,args)
        estimate=run_quality.estimate(db,query,args,cfg)
        affected=run_quality.affected(db,cfg,p.terms())
    return dict(counts=counts,signature=signature(cfg),config=cfg,estimate=estimate,
                affected=len(affected),selection=run_quality.digest(affected))


def confirm(p, data):
    jid = int(data['id'])
    cfg = p.settings()
    if signature(cfg) != data.get('signature'):
        raise ValueError('工程配置发生变化，请重新核对')
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            """SELECT progress FROM operations JOIN jobs ON jobs.id=job
            WHERE job=? AND kind='workflow' AND state='paused'""",
            (jid,),
        ).fetchone()
        if not row or (progress := json.loads(row[0])).get('step') != 'confirm':
            raise ValueError('任务已提交或取消')
        counts = data.get('counts', {})
        if not isinstance(counts, dict) or any(
            type(counts.get(k)) is not int or counts[k] < 0 for k in ('text', 'image')
        ):
            raise ValueError('翻译数量无效')
        plan = choices(cfg, data, counts)
        if data.get('refresh') is True and 'text' in plan['kinds']:
            plan.update(refresh=data.get('affected'),selection=data.get('selection'))
        reserve(db, p, jid, progress, plan)
        plan.pop('refresh',None)
        plan.pop('selection',None)
        if data.get('remember') is True and plan['kinds']:
            db.execute("INSERT OR REPLACE INTO config VALUES('workflowPlan',?)", (json.dumps(plan),))
        else:
            db.execute("DELETE FROM config WHERE key='workflowPlan'")
        db.execute("UPDATE jobs SET state='queued' WHERE id=?", (jid,))
    p.event.set()
    return {'id': jid}


def advance(p, activity, step, **changes):
    activity(step=step, **changes)
    with p.db() as db:
        activity.checkpoint(db)
    activity.saved = dict(activity.progress)


def prepare(p, activity, cfg):
    from .project_jobs import queue_candidates, queue_counts

    auto_translate.prepare(p, cfg.get('legacySource', ''), activity)
    activity(current='核对本次模型和数量', done=0, total=0)
    plan = json.loads(cfg.get('workflowPlan', '{}'))
    auto = not activity.progress.get('configure') and plan.get('signature') == signature(cfg)
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        counts = queue_counts(db, *queue_candidates(p, {}))
        activity(available=counts)
        if auto and all(counts[k] <= plan['limits'][k] for k in plan['kinds']):
            reserve(db, p, activity.id, activity.progress, plan)
            activity.saved = dict(activity.progress)
            return
        with p.task_lock:
            activity(step='confirm', current='请确认本次范围和费用', expandedScope=bool(auto))
            activity.checkpoint(db)
            activity.request = 'paused'
    raise InterruptedError()


def totals(db, jid):
    return dict(db.execute('SELECT state,count(*) FROM work WHERE job=? GROUP BY state', (jid,)))


def translate(p, activity, cfg):
    from .project_jobs import perform_batch

    jid = activity.id
    with p.db() as db:
        counts = totals(db, jid)
        candidates = [
            dict(r)
            for r in db.execute(
                "SELECT source,target FROM term_candidates WHERE job=? AND target!=''", (jid,)
            )
        ]
    total = sum(counts.values())
    activity(done=total - counts.get('pending', 0), total=total, current='准备翻译')
    if counts.get('pending'):
        with model_center.session(p, jid, cfg) as context:
            context.terms=p.terms()
            context.glossary={t['source']:t['target'] for t in context.terms}
            if activity.progress['scope']['text']:
                with p.db() as db:
                    run_quality.remember(db,jid,cfg,context.terms)
            context.proof=activity.progress['plan'].get('proof',False)
            context.reconnect=activity.progress['plan'].get('reconnect',False)
            context.activity = activity
            context.candidates = candidates
            while True:
                activity()
                result = perform_batch(p, jid, cfg, context)
                if result is None:
                    break
                processed, reason = result
                activity(done=activity.progress['done'] + processed)
                if reason:
                    break
    with p.db() as db:
        counts = totals(db, jid)
        if counts.get('failed'):
            reason = db.execute(
                "SELECT error FROM work WHERE job=? AND state='failed' ORDER BY entry DESC LIMIT 1", (jid,)
            ).fetchone()[0]
            advance(
                p,
                activity,
                'translate',
                done=total - counts.get('pending', 0),
                current='异常条目已保留，修正后可重试',
            )
            error = Blocked if counts.get('done') else ValueError
            raise error(reason)
    advance(p, activity, 'check', done=total, total=total, current='检查本次翻译结果')


def check(p, activity, cfg):
    jid = activity.id
    with p.db() as db:
        stale = db.execute(
            """SELECT count(*) FROM work w JOIN entries e ON w.entry=e.id JOIN assets a ON e.asset=a.id
            WHERE w.job=? AND a.active AND e.active AND e.status IN ('changed','missing')""",
            (jid,),
        ).fetchone()[0]
        if stale:
            raise Blocked(f'{stale} 项在翻译期间变化，已保留当前结果，请重新扫描后补译')
        required = cfg['review'] == 'required'
        eligible = db.execute(
            'SELECT count(*)'
            + VIEW
            + " AND a.reader!='image-text' AND e.target!='' AND e.status IN ('approved','draft')"
            + (" AND e.status='approved'" if required else '')
        ).fetchone()[0]
        drafts = db.execute(
            'SELECT count(*)' + VIEW + " AND a.reader!='image-text' AND e.status='draft'"
        ).fetchone()[0]
    build = activity.progress['plan']['build'] and bool(eligible)
    note = ''
    if not build:
        if not activity.progress['plan']['build']:
            note = '只翻译，未请求构建'
        else:
            note = '仅打包已校对内容，暂无可打包条目' if required and drafts else '没有需要打包的修改'
    advance(
        p,
        activity,
        'build' if build else 'complete',
        eligible=eligible,
        excluded=drafts if required else 0,
        buildNote=note,
        current='准备构建' if build else note,
    )


def run(p, row, activity):
    from .project_jobs import delivery_operation

    cfg = p.settings()
    stats = activity.progress
    if stats['step'] == 'prepare':
        prepare(p, activity, cfg)
    if stats['step'] == 'confirm':
        activity.request = 'paused'
        raise InterruptedError()
    if stats['step'] == 'terms':
        model_center.extract_terms(p, activity)
        advance(
            p, activity, 'translate', done=0, total=sum(stats['scope'].values()), current='准备应用本次术语'
        )
    if stats['step'] == 'translate':
        translate(p, activity, cfg)
    if stats['step'] == 'check':
        check(p, activity, cfg)
    if stats['step'] == 'build':
        delivery_operation(p, {'kind': 'build', 'id': row['id'], 'source': ''}, activity)
        advance(p, activity, 'complete', current='汉化包已构建')
    n = sum(stats['scope'].values())
    activity(done=n, total=n)
    return '汉化完成 · ' + ('已生成汉化包' if stats.get('output') else stats.get('buildNote', '查看报告'))


def report(p, jid):
    from .project_jobs import jobs

    row = next(iter(jobs(p, jid=jid)), None)
    if not row or row['kind'] != 'workflow':
        raise ValueError('未找到本次汉化任务')
    with p.db() as db:
        row['results'] = totals(db, jid)
        proof=db.execute('SELECT reviewed,changed,rejected FROM proof_stats WHERE job=?',(jid,)).fetchone()
        row['proof']=dict(proof) if proof else None
        row['issues'] = [
            dict(r)
            for r in db.execute(
                """SELECT w.entry,w.error,a.path,e.slot,e.source,a.reader
               FROM work w JOIN entries e ON e.id=w.entry JOIN assets a ON a.id=e.asset
               WHERE w.job=? AND w.state='failed' ORDER BY w.entry LIMIT 100""",
                (jid,),
            )
        ]
        row['skippedImages'] = db.execute(
            """SELECT count(*) FROM work w JOIN entries e ON e.id=w.entry
              WHERE w.job=? AND w.state='done' AND e.status='no_text' AND e.rev=w.rev+1""",
            (jid,),
        ).fetchone()[0]
    return row
