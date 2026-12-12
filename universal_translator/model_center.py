"""Local model library, project routing and per-job usage limits."""

import json
import math
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from . import text_cli

ROLES = ('text', 'image', 'vision', 'verify', 'proof', 'terms', 'fallback')
DEFAULTS = {
    'parallel': 1,
    'rpm': 0,
    'timeout': 180,
    'retries': 1,
    'budget': 0,
    'textPrice': '',
    'imagePrice': '',
    'prompts': {},
    'roles': {},
}
current = ContextVar('model_job', default=None)
purpose = ContextVar('model_role', default='text')


def tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS invalid_batches(job INTEGER PRIMARY KEY, consecutive INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS mc_terms(source TEXT PRIMARY KEY,target TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS ai_terms(id TEXT PRIMARY KEY,data TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS ai_runs(job INTEGER PRIMARY KEY,profile TEXT,vocab TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS proof_cache(id TEXT PRIMARY KEY,job INTEGER,draft TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS proof_stats(job INTEGER PRIMARY KEY,reviewed INTEGER,changed INTEGER,rejected INTEGER)")
    db.execute("""CREATE TABLE IF NOT EXISTS job_usage(
         job INTEGER PRIMARY KEY REFERENCES jobs(id), calls INTEGER DEFAULT 0, images INTEGER DEFAULT 0,
         tokens INTEGER DEFAULT 0, cached INTEGER DEFAULT 0, processed INTEGER DEFAULT 0,
         unpriced INTEGER DEFAULT 0, cost INTEGER DEFAULT 0, fallbacks INTEGER DEFAULT 0,
         seconds REAL DEFAULT 0, retries INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS term_candidates(
         source TEXT PRIMARY KEY,target TEXT NOT NULL,job INTEGER NOT NULL REFERENCES jobs(id))""")


def library(p):
    with p.shared.connect() as db:
        row = db.execute("SELECT value FROM settings WHERE key='models'").fetchone()
    return json.loads(row[0]) if row else {}


def save_model(p, item):
    from . import project_ai as ai

    models = library(p)
    identity = item.get('id') or uuid.uuid4().hex
    if item.get('id') and identity not in models:
        raise ValueError('预设不存在，请重新打开 AI 中心')
    if item.get('remove'):
        models.pop(identity)
    else:
        name = item['name'].strip()
        model = item['model'].strip()
        if not name or not model or len(name) > 64 or len(model) > 200:
            raise ValueError('请填写预设名与模型名称')
        if any(m['name'] == name and k != identity for k, m in models.items()):
            raise ValueError('预设名称已存在')
        engine = item['engine']
        if engine not in ('openai', 'ollama', *text_cli.ENGINES, 'lmstudio', 'grsai', 'edit'):
            raise ValueError('不支持的模型类型')
        kind = 'image' if engine in ('grsai', 'edit') else 'text'
        url = '' if engine in text_cli.ENGINES else ai.address(item['address'])
        record = {'name': name, 'kind': kind, 'model': model, 'address': url, 'engine': engine}
        if kind == 'image':
            record['protocol'] = 'grsai' if engine == 'grsai' else 'openai'
        models[identity] = record
        if url and item.get('key'):
            p.credentials.save(kind, url, item['key'])
    with p.shared.connect() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('models',?)", (json.dumps(models),))
    return {'models': models, 'id': identity}


def policy(cfg):
    return DEFAULTS | json.loads(cfg.get('aiPolicy', '{}'))


def set_policy(p, data):
    cfg = p.settings()
    old = policy(cfg)
    models = library(p)
    params = {}
    for key, low, high in [('parallel', 1, 4), ('rpm', 0, 600), ('timeout', 5, 900), ('retries', 0, 3)]:
        n = data.get(key, DEFAULTS[key])
        if type(n) is not int or not low <= n <= high:
            label = {
                'parallel': '并行数',
                'rpm': '每分钟请求上限',
                'timeout': '请求超时',
                'retries': '重试次数',
            }[key]
            raise ValueError(f'{label}必须是 {low} 到 {high} 的整数')
        params[key] = n
    for key in ('budget', 'textPrice', 'imagePrice'):
        raw = data.get(key, DEFAULTS[key])
        if raw == '' and key != 'budget':
            params[key] = ''
            continue
        if raw is None:
            raise ValueError('请填写有效的费用')
        n = float(raw)
        if not math.isfinite(n) or n < 0 or n > 1_000_000 or n != round(n, 6):
            raise ValueError('费用应为 0 到 1000000 元，最多保留六位小数')
        params[key] = round(n, 6)
    params['prompts'] = {}
    params['roles'] = {}
    updates = {}
    for role in ROLES:
        hint = str(data.get('prompts', {}).get(role, '')).strip()
        if len(hint) > 2000:
            raise ValueError('单个提示词最多 2000 字')
        if hint:
            params['prompts'][role] = hint
        identity = data.get('roles', {}).get(role)
        if not identity:
            continue
        record = models.get(identity)
        if not record and old['roles'].get(role, {}).get('id') == identity:
            record = old['roles'][role]
        kind = 'image' if role == 'image' else 'text'
        if not record or record['kind'] != kind:
            raise ValueError('预设已删除或类型不匹配')
        if role in ('vision', 'verify') and record['engine'] in text_cli.ENGINES:
            raise ValueError('识字与图片质检需要支持视觉的 HTTP 接口')
        params['roles'][role] = record | {'id': identity}
        if role in ('text', 'image'):
            info = json.loads(cfg.get(role, '{}'))
            if role == 'image':
                info.update(protocol=record['protocol'])
            else:
                info = {'engine': record['engine']} if record['engine'] != 'openai' else {}
            info.update(address=record['address'], model=record['model'])
            updates[role] = json.dumps(info)
    updates['aiPolicy'] = json.dumps(params)
    with p.db() as db:
        db.executemany('INSERT OR REPLACE INTO config VALUES (?,?)', updates.items())


def summary(p):
    cfg = p.settings()
    with p.db() as db:
        usage = [
            dict(r)
            for r in db.execute(
                'SELECT u.*,j.name,j.state FROM job_usage u JOIN jobs j ON u.job=j.id ORDER BY job DESC LIMIT 50'
            )
        ]
        totals = dict(
            db.execute("""SELECT sum(calls) calls,sum(images) images,sum(tokens) tokens,sum(cost) cost,
            sum(unpriced) unpriced,sum(cached) cached,sum(processed) processed,sum(fallbacks) fallbacks,
            sum(seconds) seconds,sum(retries) retries FROM job_usage""").fetchone()
        )
        candidates = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM term_candidates WHERE target!='' ORDER BY job DESC,source LIMIT 200"
            )
        ]
    return {
        'models': library(p),
        'policy': policy(cfg),
        'usage': usage,
        'totals': totals,
        'candidates': candidates,
    }


@contextmanager
def role(name):
    token = purpose.set(name)
    try:
        yield
    finally:
        purpose.reset(token)


@contextmanager
def session(p, jid, cfg):
    ctx = Session(p, jid, cfg)
    token = current.set(ctx)
    started = time.monotonic()
    try:
        yield ctx
    finally:
        current.reset(token)
        if jid is not None:
            with p.db() as db:
                db.execute(
                    'UPDATE job_usage SET seconds=seconds+? WHERE job=?', (time.monotonic() - started, jid)
                )


class Session:
    def __init__(self, p, jid, cfg):
        self.p = p
        self.jid = jid
        self.options = policy(cfg)
        self.roles = self.options['roles']
        self.text_limit = 64
        self.lock = threading.Lock()
        self.stage = lambda _: None
        self.stop = p.stopping.is_set
        if jid is None:
            # Image preview uses the draft text and drawing settings. Only visual
            # roles come from the project, with their own endpoint credentials.
            self.roles = {k: v for k, v in self.roles.items() if k in ('vision', 'verify')}
        else:
            with p.db() as db:
                db.execute('INSERT OR IGNORE INTO job_usage(job) VALUES (?)', (jid,))

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while (remaining := end - time.monotonic()) > 0:
            if self.stop():
                raise InterruptedError()
            time.sleep(min(0.25, remaining))

    def reserve(self, image=False, cli=False):
        if self.jid is None:
            return
        price = self.options['imagePrice' if image else 'textPrice']
        limit = round(self.options['budget'] * 1_000_000)
        if limit and price == '' and not cli:
            raise ValueError('已启用任务预算，请先在 AI 中心填写本类调用的估算单价')
        cost = 0 if cli else round((price or 0) * 1_000_000)
        with self.lock:
            if self.stop():
                raise InterruptedError()
            rpm = self.options['rpm']
            if rpm:
                self.sleep(self.p.next_model_call - time.monotonic())
                self.p.next_model_call = time.monotonic() + 60 / rpm
            with self.p.db() as db:
                changed = db.execute(
                    """UPDATE job_usage SET calls=calls+1,images=images+?,cost=cost+?,
                    unpriced=unpriced+? WHERE job=? AND (?=0 OR cost+?<=?)""",
                    (int(image), cost, int(not cli and price == ''), self.jid, limit, cost, limit),
                ).rowcount
                if not changed:
                    raise ValueError('本任务已达到预估费用上限，请调整 AI 中心的预算后重试')

    def count(self, tokens=0, retries=0, fallbacks=0):
        if self.jid is None:
            return
        with self.p.db() as db:
            db.execute(
                'UPDATE job_usage SET tokens=tokens+?,retries=retries+?,fallbacks=fallbacks+? WHERE job=?',
                (tokens, retries, fallbacks, self.jid),
            )

    def text(self, callback, settings, key, batch, task):
        from . import project_ai as ai
        # Long cooldowns are opt-in. Never automatically resubmit a drawing request.
        for attempt in range(3):
            try:
                return self._text(callback, settings, key, batch, task)
            except ai.TemporaryModelError as exc:
                if attempt==2 or not getattr(self,'reconnect',False) or exc.retry_after>120:
                    raise
                delay=max(exc.retry_after,(15,60)[attempt])
                self.count(retries=1)
                self.stage(f'网络暂不可用 · {delay} 秒后重连 {attempt+1}/2')
                self.sleep(delay)

    def _text(self, callback, settings, key, batch, task):
        from . import project_ai as ai

        model = self.roles.get(task)
        if model:
            settings = model
            key = self.p.credentials.get('text', model['address']) if model['address'] else ''
        tip = self.options['prompts'].get(task, '')
        if tip:
            batch = dict(batch, style=(batch.get('style', '') + '\n' + tip).strip())
        fallback = self.roles.get('fallback')
        for attempt in range(self.options['retries'] + 1):
            try:
                if settings.get('engine') in text_cli.ENGINES:
                    self.reserve(cli=settings['engine'] == 'ollama-cli')
                return callback(settings, key, batch)
            except ai.TemporaryModelError as exc:
                if attempt >= self.options['retries'] or exc.retry_after > 30:
                    if not fallback or (settings['model'], settings['address']) == (
                        fallback['model'],
                        fallback['address'],
                    ):
                        raise
                    self.stage('主接口暂不可用 · 切换至 ' + fallback['name'])
                    self.count(fallbacks=1)
                    if fallback['engine'] in text_cli.ENGINES:
                        self.reserve(cli=fallback['engine'] == 'ollama-cli')
                    alt_key = (
                        self.p.credentials.get('text', fallback['address']) if fallback['address'] else ''
                    )
                    return callback(fallback, alt_key, batch)
                self.count(retries=1)
                self.stage(f'文本接口暂不可用 · 自动重试 {attempt + 1}/{self.options["retries"]}')
                self.sleep(max(exc.retry_after, 2**attempt))

    def translate(self, callback, settings, key, batch):
        task = purpose.get()
        if task=='text' and self.jid is not None and (self.roles.get('proof') or getattr(self,'proof', False)):
            from .run_quality import review
            return review(self,callback,settings,key,batch)
        return self.text(callback, settings, key, batch, task)


def image_models(project, cfg, settings, text):
    from . import project_ai as ai

    text = dict(text or json.loads(cfg.get('text', '{}')))
    current_session = current.get()
    visual = current_session.roles.get('vision') if current_session else None
    if not text.get('model') or (
        not visual and (not text.get('address') or text.get('engine') in text_cli.ENGINES)
    ):
        raise ValueError('请配置文本翻译模型，并在 AI 中心选择支持看图的文字识别模型')
    url = text['address'] = ai.address(text['address']) if text.get('address') else ''
    text_key = text.pop('key', '') or (project.credentials.get('text', url) if url else '')
    vision = {'model': settings.get('visionModel') or text['model'], 'address': url}
    if visual:
        vision = {'model': visual['model'], 'address': visual['address']}
    return text, text_key, vision


def split_translate(settings, key, body, workers):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from . import project_ai as ai

    def send(batch, depth=0):
        rows = batch['entries']
        try:
            return ai.translate_text(settings, key, batch), {}
        except ai.RequestTooLarge as exc:
            if len(rows) == 1 or depth >= 5:
                return {}, {r['id']: str(exc) for r in rows}
            ctx = current.get()
            size = (len(rows) + 1) // 2
            if ctx:
                # Keep the learned limit for subsequent batches of this workflow only.
                with ctx.lock:
                    ctx.text_limit = min(ctx.text_limit, size)
                ctx.stage(f'请求过大 · 自动拆分 {len(rows)} 条')
            results, failures = {}, {}
            for chunk in (rows[:size], rows[size:]):
                smaller = dict(batch, batchId=uuid.uuid4().hex, entries=chunk, referenceOnly=[])
                success, errors = send(smaller, depth + 1)
                results.update(success)
                failures.update(errors)
                if errors:
                    # Preserve the completed half, never fan out after a service error.
                    failures.update({r['id']: next(iter(errors.values())) for r in rows if r['id'] not in results})
                    break
            return results, failures
        except ai.BatchFormatError:
            # Missing IDs go to the smaller repair pass with the legacy response schema.
            return {}, {}
        except (ValueError, InterruptedError) as exc:
            return {}, {r['id']: str(exc) or '请求已中断' for r in rows}

    entries = body['entries']
    if workers == 1 or len(entries) < 2:
        return send(body)
    size = (len(entries) + workers - 1) // workers
    results, failures = {}, {}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='translation') as pool:
        pending = []
        for start in range(0, len(entries), size):
            batch = dict(body, batchId=uuid.uuid4().hex, entries=entries[start : start + size])
            pending.append(pool.submit(copy_context().run, send, batch))
        for future in pending:
            success, errors = future.result()
            results.update(success)
            failures.update(errors)
    return results, failures


def extract_terms(p, activity):
    from . import auto_translate
    from . import project_ai as ai
    from . import project_formats as fmt

    cfg = p.settings()
    info = json.loads(cfg.get('text', '{}'))
    if not info.get('model') and 'terms' not in policy(cfg)['roles']:
        raise ValueError('请先配置文本模型或术语提取模型')
    words = activity.saved.get('sample')
    start_at = activity.saved.get('done', 0) if words is not None else 0
    found = activity.saved.get('found', 0) if words is not None else 0
    terms = p.terms()
    if words is None:
        known = {t['source'] for t in terms}
        with p.db() as db:
            selected = activity.saved.get('step') == 'terms'
            origin = (
                'work w JOIN entries e ON e.id=w.entry AND w.job=? AND w.rev=e.rev'
                if selected
                else 'entries e'
            )
            candidates = db.execute(
                """WITH sample AS (SELECT e.source FROM """
                + origin
                + """ JOIN assets a ON a.id=e.asset
                WHERE e.active AND a.active AND a.reader IN ('ldt','lang','ftb','ftb-lang','image-text')
                AND length(e.source) BETWEEN 2 AND 32 AND instr(e.source,char(10))=0 LIMIT 25000)
                SELECT s.source,count(*) AS n FROM sample s LEFT JOIN terms t ON t.source=s.source
                LEFT JOIN term_candidates c ON c.source=s.source WHERE t.source IS NULL AND c.source IS NULL
                GROUP BY s.source ORDER BY n DESC,s.source""",
                (activity.id,) if selected else (),
            )
            words = []
            for row in candidates:
                if row[0] not in known:
                    words.append(row[0])
                if len(words) >= 96:
                    break
            activity(total=len(words), done=0, sample=words)
            activity.checkpoint(db)
    with session(p, activity.id, cfg) as ctx, role('terms'):
        ctx.reconnect = activity.saved.get('plan',{}).get('reconnect',False)
        ctx.stop = lambda: bool(activity.request or p.stopping.is_set())
        ctx.stage = lambda message: activity(current=message)
        for start in range(start_at, len(words), 32):
            batch = words[start : start + 32]
            activity(current='AI 筛选专名和常用术语', done=start)
            body = {
                'batchId': uuid.uuid4().hex,
                'game': cfg['game'],
                'sourceLanguage': cfg['sourceLanguage'],
                'targetLanguage': 'zh-Hans',
                'glossary': auto_translate.glossary_for(terms, '\n'.join(batch)),
                'style': '筛选可反复使用的专名、物品名和游戏术语。复合词沿用 glossary 中已有的译名。只为确定的术语给出精炼译名，非术语返回空字符串。',
                'entries': [
                    {
                        'id': str(i),
                        'source': name,
                        'context': '术语候选',
                        'protected': fmt.protected('png', name),
                    }
                    for i, name in enumerate(batch)
                ],
            }
            key = p.credentials.get('text', info['address']) if info.get('address') else ''
            values = ai.translate_text(info, key, body)
            if activity.request == 'cancelled':
                raise InterruptedError()
            with p.db() as db:
                db.execute('BEGIN IMMEDIATE')
                for i, name in enumerate(batch):
                    value = values.get(str(i))
                    if not isinstance(value, str) or len(value) > 64:
                        continue
                    if not value.strip() or name == value.strip():
                        # Keep explicit non-terms out of subsequent paid samples.
                        db.execute(
                            "INSERT OR IGNORE INTO term_candidates VALUES(?,'',?)", (name, activity.id)
                        )
                        continue
                    if not auto_translate.compatible_candidate(name, value, body['glossary']):
                        continue
                    try:
                        fmt.validate_ai('png', name, value, cfg['sourceLanguage'])
                    except ValueError:
                        continue
                    found += db.execute(
                        'INSERT OR IGNORE INTO term_candidates VALUES(?,?,?)',
                        (name, value.strip(), activity.id),
                    ).rowcount
                # Finish a paid batch before honouring pause. A resume continues
                # from this exact sample, including words the model rejected.
                with p.task_lock:
                    if activity.request == 'cancelled':
                        raise InterruptedError()
                    activity.progress.update(done=start + len(batch), found=found)
                    activity.checkpoint(db)
            activity()
    activity.progress.pop('sample', None)
    return f'已提取 {found} 条候选 · 在 AI 中心的术语候选页确认'


def accept_terms(p, items, discard=False):
    if not isinstance(items, list) or len(items) > 200 or not all(isinstance(s, str) for s in items):
        raise ValueError('请选择候选术语')
    saved = 0
    known = {t['source'] for t in p.terms()} if not discard else set()
    with p.db() as db:
        for word in items:
            if not discard and word not in known:
                saved += db.execute(
                    "INSERT OR IGNORE INTO terms SELECT source,target FROM term_candidates WHERE source=? AND target!=''",
                    (word,),
                ).rowcount
            db.execute("UPDATE term_candidates SET target='' WHERE source=?", (word,))
    return {'saved': saved}
