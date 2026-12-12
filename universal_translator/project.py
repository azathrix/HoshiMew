"""Portable project store. Blobs are immutable; SQLite owns entry identities and revisions."""

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from game_plugins.resources import file_digest

from . import image_entries, model_center, picture_regions, text_cli
from . import project_formats as fmt
from .project_ai import address

OPERATIONS = """CREATE TABLE IF NOT EXISTS operations (
 job INTEGER PRIMARY KEY REFERENCES jobs(id), kind TEXT NOT NULL, source TEXT NOT NULL,
 progress TEXT NOT NULL DEFAULT '{}')"""
SCHEMA = (
    """
CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE containers (path TEXT PRIMARY KEY, stamp TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE assets (id INTEGER PRIMARY KEY, reader TEXT NOT NULL, grp TEXT NOT NULL, path TEXT NOT NULL,
 container TEXT NOT NULL, hash TEXT NOT NULL, existing_hash TEXT NOT NULL, active INTEGER DEFAULT 1,
 UNIQUE(reader,grp,path));
CREATE INDEX assets_container ON assets(container,active);
CREATE TABLE entries (id INTEGER PRIMARY KEY, asset INTEGER NOT NULL REFERENCES assets(id), slot TEXT NOT NULL,
 source TEXT NOT NULL, existing TEXT NOT NULL, target TEXT DEFAULT '', previous TEXT DEFAULT '',
 status TEXT NOT NULL, rev INTEGER DEFAULT 0, active INTEGER DEFAULT 1, UNIQUE(asset,slot));
CREATE INDEX entries_status ON entries(active,status);
CREATE INDEX entries_memory ON entries(asset,source) WHERE target!='' AND active=1;
CREATE TABLE terms (source TEXT PRIMARY KEY, target TEXT NOT NULL);
CREATE TABLE jobs (id INTEGER PRIMARY KEY, name TEXT NOT NULL, state TEXT NOT NULL, force INTEGER NOT NULL DEFAULT 0, created TEXT DEFAULT CURRENT_TIMESTAMP,
 error TEXT DEFAULT '');
CREATE TABLE work (job INTEGER NOT NULL REFERENCES jobs(id), entry INTEGER NOT NULL REFERENCES entries(id), rev INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', error TEXT DEFAULT '', remote TEXT DEFAULT '', remote_profile TEXT DEFAULT '',
 PRIMARY KEY(job,entry));
CREATE INDEX work_pending ON work(job,state,entry);
CREATE INDEX work_entry ON work(entry,state);
"""
    + OPERATIONS
    + '; CREATE TABLE archived_jobs (job INTEGER PRIMARY KEY REFERENCES jobs(id))'
)
VIEW = """ FROM entries e JOIN assets a ON a.id=e.asset WHERE a.active=1 AND e.active=1 """
COLUMNS = """e.id,e.slot,e.source,e.existing,e.target,e.previous,e.status,e.rev,a.grp,a.path,a.reader"""


# Drive listing and summaries by the smaller set of active resources.
RESOURCE_VIEW = ' FROM assets a CROSS JOIN entries e ON e.asset=a.id WHERE a.active=1 AND e.active=1 '


def listing_indexes(db):
    db.execute('CREATE INDEX IF NOT EXISTS entries_asset_state ON entries(asset,status) WHERE active=1')
    db.execute('CREATE INDEX IF NOT EXISTS assets_order ON assets(grp,path) WHERE active=1')
    db.execute('CREATE INDEX IF NOT EXISTS entries_page ON entries(asset,id) WHERE active=1')


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=90)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        with db:
            yield db
    finally:
        db.close()


class Project:
    def __init__(self, root, shared, credentials):
        self.root = Path(root).resolve()
        self.path = self.root / 'project.sqlite3'
        self.plugin_signature = ''
        self.shared = shared
        self.credentials = credentials
        self.operation = ''
        self.message = ''
        self.last_error = ''
        self.last_output = ''
        self.event = threading.Event()
        self.stopping = threading.Event()
        self.worker = None
        self.task_lock = threading.RLock()
        self.activity = None
        self.translation_stage = None
        self.next_model_call = 0.0
        self.diagnostic_stages = {}
        self.diagnostics = {k: threading.Lock() for k in ('text', 'image')}

    @classmethod
    def create(cls, root, name, source, game, shared, credentials):
        p = cls(root, shared, credentials)
        source = Path(source).resolve(strict=True)
        if (
            game not in fmt.PROFILES
            or not name.strip()
            or (source.is_file() and (game != 'minecraft' or source.suffix.lower() not in {'.jar', '.zip'}))
        ):
            raise ValueError('请选择有效的工程类型和游戏来源')
        if source == p.root or source.is_relative_to(p.root):
            raise ValueError('请分别选择游戏来源与工程目录')
        p.root.mkdir(parents=True, exist_ok=True)
        if any(p.root.iterdir()):
            raise ValueError('请为新工程选择空目录；已有工程可直接打开')
        with p.path.open('xb'):
            pass
        with p.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            listing_indexes(db)
            model_center.tables(db)
            db.executemany(
                'INSERT INTO config VALUES (?,?)',
                [
                    ('schema', '3'),
                    ('name', name.strip()),
                    ('game', game),
                    ('source', str(source)),
                    ('review', 'optional'),
                    ('packFormat', (fmt.client_pack_format(source) if game=='minecraft' else None) or '15'),
                ],
            )
            with shared.connect() as local:
                defaults = local.execute("SELECT value FROM settings WHERE key='newProjectAI'").fetchone()
            if defaults:
                db.executemany(
                    'INSERT OR REPLACE INTO config VALUES (?,?)',
                    (
                        (k, v)
                        for k, v in json.loads(defaults[0]).items()
                        if k in ('text', 'image', 'textPolicy')
                    ),
                )
            starter_terms = getattr(fmt.ADAPTERS.get(game), 'STARTER_TERMS', ())
            if starter_terms:
                db.executemany(
                    'INSERT OR IGNORE INTO terms VALUES (?,?)', [(s, t) for s, t, _ in starter_terms]
                )
        return p

    def db(self):
        return connect(self.path)

    def settings(self):
        if not self.path.is_file():
            raise ValueError('此目录没有翻译工程')
        with self.db() as db:
            cfg = dict(db.execute('SELECT key,value FROM config'))
            if cfg.get('game') not in fmt.PROFILES:
                raise ValueError('请先安装此工程使用的游戏读写器：' + cfg.get('game', '未知'))
            listing_indexes(db)
            image_entries.ensure_tables(db)
            model_center.tables(db)
            if cfg.get('schema') == '1':
                db.execute('BEGIN IMMEDIATE')
                if 'force' not in {r['name'] for r in db.execute('PRAGMA table_info(jobs)')}:
                    db.execute('ALTER TABLE jobs ADD COLUMN force INTEGER NOT NULL DEFAULT 0')
                db.execute(
                    "CREATE INDEX IF NOT EXISTS entries_memory ON entries(asset,source) WHERE target!='' AND active=1"
                )
                db.execute("UPDATE config SET value='2' WHERE key='schema'")
                cfg['schema'] = '2'
            if cfg.get('schema') == '2':
                db.execute(OPERATIONS)
                db.execute("UPDATE config SET value='3' WHERE key='schema'")
                cfg['schema'] = '3'
            if 'legacySource' not in cfg:
                old = db.execute(
                    "SELECT source FROM operations JOIN jobs ON jobs.id=operations.job WHERE kind='import' AND state='done' ORDER BY job DESC LIMIT 1"
                ).fetchone()
                if old:
                    cfg['legacySource'] = old[0]
            db.execute(
                'CREATE TABLE IF NOT EXISTS archived_jobs (job INTEGER PRIMARY KEY REFERENCES jobs(id))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS atlas_work (job INTEGER, entry INTEGER, data TEXT NOT NULL, '
                'PRIMARY KEY(job,entry), FOREIGN KEY(job,entry) REFERENCES work(job,entry))'
            )
            image_entries.upgrade(db)
        if cfg.get('schema') != '3':
            raise ValueError('不支持此工程版本')
        cfg['sourceLanguage'] = fmt.PROFILES[cfg['game']]['language']
        return cfg

    def configure(self, data):
        cfg = self.settings()
        updates = {}
        if 'review' in data:
            if data['review'] not in {'optional', 'required'}:
                raise ValueError('校对策略无效')
            updates['review'] = data['review']
        if 'packFormat' in data:
            n = int(data['packFormat'])
            if not 1 <= n <= 999:
                raise ValueError('资源包格式编号无效')
            updates['packFormat'] = str(n)
        if 'source' in data:
            source = Path(data['source']).resolve(strict=True)
            if source == self.root or source.is_relative_to(self.root):
                raise ValueError('请选择工程目录以外的游戏来源')
            updates['source'] = str(source)
        if 'legacySource' in data:
            updates['legacySource'] = data['legacySource'].strip()
        if 'textPolicy' in data:
            policy = data['textPolicy']
            limit, budget = int(policy['batchSize']), int(policy['charBudget'])
            if not 1 <= limit <= 64 or not 256 <= budget <= 32000:
                raise ValueError('每批可选 1–64 条、256–32000 个原文字符')
            guide = policy.get('guide', '').strip()
            if len(guide) > 2000:
                raise ValueError('翻译风格说明最多 2000 字')
            if policy.get('memory') not in ('approved', 'fallback'):
                raise ValueError('请选择有效的旧译复用策略')
            updates['textPolicy'] = json.dumps(
                dict(batchSize=limit, charBudget=budget, guide=guide, memory=policy['memory'],
                     compact=policy.get('compact', True) is True)
            )
        for kind in ('text', 'image'):
            if kind not in data:
                continue
            item = data[kind]
            engine = item.get('engine', 'openai') if kind == 'text' else 'openai'
            if engine not in ('openai', 'ollama', 'lmstudio', *text_cli.ENGINES):
                raise ValueError('不支持此文本引擎')
            url = '' if engine in text_cli.ENGINES else address(item['address'])
            if not item['model'].strip():
                raise ValueError('请输入模型名称')
            info = {'address': url, 'model': item['model'].strip()}
            if kind == 'text' and engine != 'openai':
                info['engine'] = engine
            if kind == 'image':
                if item['protocol'] not in {'grsai', 'openai'}:
                    raise ValueError('图片协议无效')
                info['protocol'] = item['protocol']
                if 'smart' in item:
                    info['smart'] = bool(item['smart'])
                    size = item.get('sheetSize', 1024)
                    if type(size) is not int or size not in (0, 512, 1024, 1536, 2048):
                        raise ValueError('拼图尺寸无效')
                    info['sheetSize'] = size
                if item.get('smart') or item.get('atlas'):
                    info['atlas'] = True
                    info['visionModel'] = str(item.get('visionModel', '')).strip()
            updates[kind] = json.dumps(info)
            if url and item.get('key'):
                self.credentials.save(kind, url, item['key'])
        if 'aiPolicy' in cfg:
            options = model_center.policy(cfg)
            for kind in ('text', 'image'):
                if kind in updates:
                    saved = options['roles'].get(kind)
                    new = json.loads(updates[kind])
                    mode = 'engine' if kind == 'text' else 'protocol'
                    if saved and any(
                        saved.get(k, 'openai') != new.get(k, 'openai') for k in ('address', 'model', mode)
                    ):
                        options['roles'].pop(kind)
            updates['aiPolicy']=json.dumps(options)
        with self.db() as db:
            db.executemany('INSERT OR REPLACE INTO config VALUES (?,?)', updates.items())
            if 'source' in updates and updates['source'] != cfg['source']:
                db.execute("UPDATE containers SET stamp=''")

        if data.get('saveDefaults'):
            saved = {k: v for k, v in (cfg | updates).items() if k in ('text', 'image', 'textPolicy')}
            with self.shared.connect() as local:
                local.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('newProjectAI',?)", (json.dumps(saved),)
                )

    def blob(self, key):
        if len(key) != 64 or any(ch not in '0123456789abcdef' for ch in key):
            raise ValueError('工程资源引用无效')
        return self.root / 'assets' / key[:2] / key[2:]

    def put(self, data):
        key = fmt.digest(data)
        path = self.blob(key)
        if not path.is_file():
            path.parent.mkdir(exist_ok=True, parents=True)
            tmp = path.with_suffix('.' + uuid.uuid4().hex)
            tmp.write_bytes(data)
            tmp.replace(path)
        return key

    def ingest(self, db, leaf, container, seen, sources, reparse=False):
        reader = fmt.READERS[leaf.reader]
        saved = db.execute(
            'SELECT * FROM assets WHERE reader=? AND grp=? AND path=?', (leaf.reader, leaf.group, leaf.path)
        ).fetchone()
        identity = (leaf.reader, leaf.group, leaf.path)
        if identity in seen or (
            saved and saved['active'] and saved['container'] != container and saved['container'] in sources
        ):
            raise ValueError(f'两个输入提供了同一资源：{leaf.group} / {leaf.path}。请检查是否重复安装')
        seen.add(identity)
        key = self.put(leaf.data)
        existing = self.put(leaf.existing) if leaf.existing else fmt.digest(b'')
        if saved:
            aid = saved['id']
            db.execute(
                'UPDATE assets SET active=1, container=?, hash=?, existing_hash=? WHERE id=?',
                (container, key, existing, aid),
            )
            if leaf.reader == 'png':
                db.execute(
                    """UPDATE assets SET active=(hash=?),container=? WHERE reader='image-text'
                    AND grp=? AND path=?""",
                    (key, container, leaf.group, leaf.path),
                )
                if saved['hash'] != key:
                    for (parent,) in db.execute('SELECT id FROM entries WHERE asset=?', (aid,)):
                        image_entries.clear_links(db, parent)
            if not reparse and saved['hash'] == key and saved['existing_hash'] == existing:
                return 0, 0
        else:
            aid = db.execute(
                'INSERT INTO assets(reader,grp,path,container,hash,existing_hash) VALUES (?,?,?,?,?,?)',
                (leaf.reader, leaf.group, leaf.path, container, key, existing),
            ).lastrowid
        regions = []
        if saved and leaf.reader == 'png':
            for r in db.execute("SELECT slot FROM entries WHERE asset=? AND slot LIKE 'region/%'", (aid,)):
                try:
                    patch = picture_regions.crop(leaf.data, r['slot'])
                except ValueError:
                    continue
                regions.append((r['slot'], self.put(patch), ''))
        db.execute('UPDATE entries SET active=0 WHERE asset=?', (aid,))
        db.execute(
            'CREATE TEMP TABLE IF NOT EXISTS incoming(slot TEXT PRIMARY KEY,source TEXT,existing TEXT)'
        )
        db.execute('DELETE FROM incoming')
        db.executemany('INSERT INTO incoming VALUES (?,?,?)', reader.entries(leaf))
        db.executemany('INSERT INTO incoming VALUES (?,?,?)', regions)
        added, updated = db.execute(
            """SELECT count(*) FILTER (WHERE e.id IS NULL),
               count(*) FILTER (WHERE e.source!=i.source OR e.existing!=i.existing)
               FROM incoming i LEFT JOIN entries e ON e.asset=? AND e.slot=i.slot""",
            (aid,),
        ).fetchone()
        db.execute(
            """INSERT INTO entries(asset,slot,source,existing,status)
            SELECT ?,slot,source,existing,CASE WHEN trim(existing)='' THEN 'missing' ELSE 'existing' END FROM incoming WHERE 1
            ON CONFLICT(asset,slot) DO UPDATE SET active=1,source=excluded.source,existing=excluded.existing,
            rev=entries.rev+(entries.source!=excluded.source OR entries.existing!=excluded.existing),
            previous=CASE WHEN entries.source!=excluded.source THEN coalesce(nullif(entries.target,''),nullif(entries.existing,''),entries.previous) ELSE entries.previous END,
            target=CASE WHEN entries.source!=excluded.source THEN '' ELSE entries.target END,
            status=CASE WHEN entries.status='ignored' THEN 'ignored' WHEN entries.status='no_text' AND entries.source=excluded.source THEN 'no_text' WHEN entries.source!=excluded.source THEN 'changed'
                 WHEN entries.status IN ('existing','missing') THEN excluded.status ELSE entries.status END""",
            (aid,),
        )
        return added, updated

    def scan(self, report=None):
        cfg = self.settings()
        root = Path(cfg['source'])
        if not root.exists():
            raise ValueError('找不到游戏来源，请在工程设置中重新定位')
        scratch = self.root / 'cache'
        scratch.mkdir(exist_ok=True)
        seen = set()
        reused = 0
        version = fmt.SCAN_VERSION + self.plugin_signature + ('-rich2' if cfg['game']=='minecraft' else '')
        reparse = version != cfg.get('scanVersion')
        totals = dict(added=0, updated=0)
        if report:
            totals.update({k: report.saved.get(k, 0) for k in totals})
            report(current='正在查找游戏资源', done=0, total=0, **totals)
        sources = dict(fmt.profile_files(root, cfg['game'], self.root))
        duplicates = fmt.prefer_current_mods(sources) if cfg['game']=='minecraft' else []
        if report:
            report(duplicateMods=duplicates)
        files = set(sources)
        with self.db() as db:
            old = {r['path']: r for r in db.execute('SELECT * FROM containers')}
            for index, (rel, input_file) in enumerate(sources.items()):
                self.message = '扫描 ' + rel
                if report:
                    report(current=rel, done=index, total=len(files), reused=reused, **totals)
                file = fmt.source_file(cfg['game'], rel, input_file)
                stat = file.stat()
                stamp = f'{stat.st_size}/{stat.st_mtime_ns}/{stat.st_ctime_ns}'
                if file != input_file:
                    stamp += '/original'
                if file.name.lower() in {'en_us.json', 'en_us.snbt'} or '/lang/en_us/' in rel:
                    other = (
                        root / rel.replace('/lang/en_us/', '/lang/zh_cn/')
                        if '/lang/en_us/' in rel
                        else file.with_name('zh_cn' + file.suffix)
                    )
                    if cfg['game'] == 'minecraft' and other.is_relative_to(root):
                        other = fmt.source_file('minecraft', other.relative_to(root).as_posix(), other)
                    stamp += '/' + (file_digest(other) if other.is_file() else '-')
                prior = old.get(rel)
                # Versioned stamps also recognize completed sources after a format upgrade was interrupted.
                if prior and (
                    prior['stamp'] == version + ':' + stamp or (not reparse and prior['stamp'] == stamp)
                ):
                    for row in db.execute(
                        'SELECT reader,grp,path FROM assets WHERE container=? AND active=1', (rel,)
                    ):
                        identity = tuple(row)
                        if identity in seen:
                            raise ValueError(f'重复资源：{row["path"]}')
                        seen.add(identity)
                    reused += 1
                    continue
                db.execute('BEGIN IMMEDIATE')
                before = file_digest(file)
                db.execute('UPDATE assets SET active=0 WHERE container=?', (rel,))
                for leaf in fmt.leaves(file, rel, cfg['game'], scratch):
                    try:
                        if report:
                            report(current=f'{rel} → {leaf.path}', **totals)
                        added, updated = self.ingest(db, leaf, rel, seen, sources, reparse)
                        totals['added'] += added
                        totals['updated'] += updated
                    except ValueError as exc:
                        raise ValueError(f'{rel} → {leaf.path}：{exc}') from exc
                after = file.stat()
                if (stat.st_mtime_ns, stat.st_size) != (after.st_mtime_ns, after.st_size):
                    raise ValueError(f'扫描期间文件已更新，请重新扫描：{rel}')
                db.execute(
                    'INSERT OR REPLACE INTO containers VALUES (?,?,?)', (rel, version + ':' + stamp, before)
                )
                if report:
                    report(done=index + 1, **totals)
                    report.checkpoint(db)
                db.commit()
            if report:
                report(current='同步术语库', done=len(files), total=len(files), reused=reused, **totals)
                report.checkpoint(db)
            for gone in old.keys() - files:
                db.execute('DELETE FROM containers WHERE path=?', (gone,))
                db.execute('UPDATE assets SET active=0 WHERE container=?', (gone,))
            if cfg['game']=='minecraft':
                db.execute('DELETE FROM mc_terms')
                # Individual mods can pick different translations for the same word.
                # Keep automatically learned vocabulary local and reject conflicts.
                db.execute("""INSERT INTO mc_terms
                    SELECT e.source, min(e.existing) FROM entries e JOIN assets a ON a.id=e.asset
                    WHERE a.reader='lang' AND e.active AND a.active AND trim(e.existing)!=''
                      AND length(e.source) BETWEEN 2 AND 80 AND trim(e.source)=e.source
                    GROUP BY e.source HAVING count(DISTINCT e.existing)=1 AND min(e.existing)!=e.source
                      AND (count(DISTINCT a.grp)>1 OR instr(e.source,' ')>0)""")
            db.execute("INSERT OR REPLACE INTO config VALUES ('scanVersion',?)", (version,))
            db.execute("INSERT OR REPLACE INTO config VALUES ('scanned',datetime('now','localtime'))")
        with self.db() as db, self.shared.connect() as shared:
            shared.executemany(
                'INSERT OR IGNORE INTO glossary VALUES (?,?,?,?,?)',
                (
                    (cfg['game'], cfg['sourceLanguage'], 'zh-Hans', s, t)
                    for s, t in db.execute('SELECT source,target FROM terms')
                ),
            )
        warning = f' · 同模组旧版本已跳过 {len(duplicates)} 个' if duplicates else ''
        return f'扫描完成 · {len(files)} 个来源，{reused} 个沿用缓存，新增 {totals["added"]:,} 条，更新 {totals["updated"]:,} 条{warning}'

    def predicate(self, data):
        where, args = '', []
        for key, col in [
            ('group', 'a.grp'),
            ('reader', 'a.reader'),
            ('status', 'e.status'),
            ('asset', 'a.id'),
            ('entry', 'e.id'),
        ]:
            if data.get(key):
                where += ' AND ' + col + '=?'
                args.append(data[key])
        if data.get('query'):
            where += ' AND (instr(lower(e.source),lower(?)) OR instr(lower(e.slot),lower(?)) OR instr(lower(a.path),lower(?)) OR instr(e.target,?) OR instr(e.existing,?))'
            args.extend([data['query']] * 5)
        return where, args

    def page(self, data):
        where, args = self.predicate(data)
        offset = max(0, int(data.get('offset', 0)))
        with self.db() as db:
            db.execute('BEGIN')
            count = db.execute('SELECT count(*)' + RESOURCE_VIEW + where, args).fetchone()[0]
            rows = db.execute(
                'SELECT ' + COLUMNS + RESOURCE_VIEW + where + ' ORDER BY a.grp,a.path,e.id LIMIT 100 OFFSET ?',
                [*args, offset],
            )
            return {
                'rows': image_entries.enrich(
                    db, [{**dict(r), 'kind': fmt.READERS[r['reader']].kind} for r in rows]
                ),
                'total': count,
            }

    def image_sequence(self, data):
        where, args = self.predicate(data)
        readers = [name for name, reader in fmt.READERS.items() if reader.kind == 'image']
        where += ' AND a.reader IN (' + ','.join('?' for _ in readers) + ')'
        args.extend(readers)
        if 'ids' in data:
            where += ' AND e.id IN (SELECT value FROM json_each(?))'
            args.append(json.dumps(data['ids']))
        with self.db() as db:
            return [
                r[0] for r in db.execute('SELECT e.id' + RESOURCE_VIEW + where + ' ORDER BY a.grp,a.path,e.id', args)
            ]

    def image_page(self, ids):
        if not isinstance(ids, list) or len(ids) > 100 or any(type(i) is not int for i in ids):
            raise ValueError('图片分页无效')
        with self.db() as db:
            rows = db.execute(
                'SELECT ' + COLUMNS + VIEW + ' AND e.id IN (SELECT value FROM json_each(?))',
                (json.dumps(ids),),
            )
            by_id = {
                r['id']: {**dict(r), 'kind': 'image'}
                for r in rows
                if fmt.READERS[r['reader']].kind == 'image'
            }
            return image_entries.enrich(db, [by_id[i] for i in ids if i in by_id])

    def overview(self):
        cfg = self.settings()
        with self.db() as db:
            counts = {}
            totals = {}
            for group, reader, status, n in db.execute(
                'SELECT a.grp,a.reader,e.status,count(*)' + RESOURCE_VIEW + ' GROUP BY a.id,e.status'
            ):
                counts[status] = counts.get(status, 0) + n
                totals[group,reader]=totals.get((group,reader),0)+n
            groups=[{'grp':g,'reader':k,'n':n} for (g,k),n in sorted(totals.items())]
        return {
            'name': cfg['name'],
            'root': str(self.root),
            'config': cfg,
            'counts': counts,
            'groups': groups,
        }

    def edit(self, item, action):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT ' + COLUMNS + VIEW + ' AND e.id=?', (item['id'],)).fetchone()
            if not row or row['rev'] != item['rev']:
                raise ValueError('条目已更新，请重新选择')
            target = row['target']
            if action == 'edit':
                if fmt.READERS[row['reader']].kind == 'image':
                    raise ValueError('请选择图片翻译任务')
                target = item['target']
                fmt.validate(row['reader'], row['source'], target)
            if action == 'approve' and not (target or row['existing']):
                raise ValueError('请先生成或填写译文')
            status = {
                'edit': 'draft',
                'approve': 'approved',
                'ignore': 'ignored',
                'restore': 'draft' if target else ('existing' if row['existing'] else 'missing'),
            }[action]
            db.execute(
                'UPDATE entries SET target=?,status=?,rev=rev+1 WHERE id=?', (target, status, item['id'])
            )
            if row['reader'] == 'image-text' and action == 'edit' and target != row['target']:
                image_entries.changed(db, [item['id']])
                self.event.set()

    def terms(self, query=''):
        cfg = self.settings()
        lang = cfg['sourceLanguage']
        with self.shared.connect() as shared:
            rows = {}
            for game, s, t in shared.execute(
                "SELECT game,source,translation FROM glossary WHERE game IN ('',?) AND language=? AND target='zh-Hans' ORDER BY game",
                (cfg['game'], lang),
            ):
                rows[s] = {
                    'source': s,
                    'target': t,
                    'shared': not game or (s in rows and rows[s]['target'] == t),
                }
        with self.db() as db:
            if cfg['game']=='minecraft':
                for s,t in db.execute('SELECT source,target FROM mc_terms'):
                    rows.setdefault(s,{'source':s,'target':t,'shared':False})
            for s, t in db.execute('SELECT source,target FROM terms'):
                rows[s] = {
                    'source': s,
                    'target': t,
                    'shared': s in rows and rows[s]['shared'] and rows[s]['target'] == t,
                }
        return sorted(
            (r for r in rows.values() if query.casefold() in (r['source'] + r['target']).casefold()),
            key=lambda r: r['source'].casefold(),
        )

    def save_term(self, data):
        s, t = data['source'].strip(), data['target'].strip()
        if not s or not t:
            raise ValueError('请填写原词和译名')
        cfg = self.settings()
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO terms VALUES (?,?)', (s, t))
            if data.get('syncImages'):
                rows = db.execute(
                    """SELECT e.id FROM image_labels i JOIN entries e ON i.entry=e.id
                    JOIN assets a ON e.asset=a.id JOIN entries p ON p.id=i.parent WHERE e.active AND a.active
                    AND i.custom=0 AND e.status='draft' AND p.status='draft' AND e.source=? AND e.target!=?""",
                    (s, t),
                ).fetchall()
                if rows:
                    fmt.validate('image-text', s, t)
                    db.executemany(
                        'UPDATE entries SET target=?,rev=rev+1 WHERE id=?', ((t, r[0]) for r in rows)
                    )
                    image_entries.changed(db, [r[0] for r in rows], custom=False)
                    self.event.set()
        lang = cfg['sourceLanguage']
        with self.shared.connect() as db:
            db.execute(
                'INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?)', (cfg['game'], lang, 'zh-Hans', s, t)
            )
            if data.get('shared'):
                db.execute(
                    'INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?)',
                    ('', cfg['sourceLanguage'], 'zh-Hans', s, t),
                )
