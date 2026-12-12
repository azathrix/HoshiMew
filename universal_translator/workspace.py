import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .project_formats import ADAPTERS

from .plugins import Entry, PLUGINS


TARGET = 'zh-Hans'
SCHEMA = """
CREATE TABLE IF NOT EXISTS resources (
    id TEXT PRIMARY KEY, plugin TEXT NOT NULL, name TEXT NOT NULL, content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    resource TEXT NOT NULL REFERENCES resources(id), key TEXT NOT NULL, source TEXT NOT NULL,
    context TEXT NOT NULL, tokens TEXT NOT NULL, existing TEXT NOT NULL, translation TEXT,
    revision INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (resource, key)
);
CREATE INDEX IF NOT EXISTS entries_source ON entries(source);
CREATE TABLE IF NOT EXISTS glossary (
    game TEXT NOT NULL, language TEXT NOT NULL, target TEXT NOT NULL, source TEXT NOT NULL,
    translation TEXT NOT NULL, PRIMARY KEY (game, language, target, source)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def entry_from_row(row):
    return Entry(row['key'], row['source'], row['context'], tuple(json.loads(row['tokens'])), row['existing'])


def validate(plugin, row, translation):
    if not isinstance(translation, str) or not translation.strip() or len(translation) > 65535:
        raise ValueError('请输入有效译文')
    plugin.validate(entry_from_row(row), translation)


class Workspace:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript(SCHEMA)
            db.executemany('INSERT OR IGNORE INTO glossary VALUES (?, ?, ?, ?, ?)',
                           [('latale', 'ko', TARGET, source, value) for source, value, _ in getattr(ADAPTERS.get('latale'), 'STARTER_TERMS', ())])

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def resources(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id, plugin, name FROM resources ORDER BY rowid DESC')]

    def plugin(self, db, resource):
        row = db.execute('SELECT plugin FROM resources WHERE id = ?', (resource,)).fetchone()
        if row is None:
            raise ValueError('请选择已导入的资源')
        return PLUGINS[row['plugin']]

    def add(self, plugin_id, name, data):
        plugin = PLUGINS.get(plugin_id)
        if plugin is None or Path(name).suffix.lower() not in plugin.extensions:
            raise ValueError('文件扩展名与选择的读写器不符')
        name = name.replace('\\', '/').rsplit('/', 1)[-1]
        digest = hashlib.sha256(plugin_id.encode() + b'\0' + name.encode() + b'\0')
        digest.update(data)
        resource = digest.hexdigest()
        with self.connect() as db:
            if db.execute('SELECT 1 FROM resources WHERE id = ?', (resource,)).fetchone():
                return resource
        scan = plugin.scan(name, data)
        if not scan.entries:
            raise ValueError('文件没有此读写器支持的可译条目')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            insert = db.execute('INSERT OR IGNORE INTO resources VALUES (?, ?, ?, ?)', (resource, plugin_id, name, data))
            if not insert.rowcount:
                return resource
            previous = {}
            if plugin.reuse_source:
                previous = {row['source']: row['translation'] for row in db.execute("""
                    SELECT e.source, e.translation FROM entries e JOIN resources r ON r.id = e.resource
                    WHERE r.plugin = ? AND e.translation IS NOT NULL ORDER BY e.rowid
                """, (plugin_id,))}
            rows = []
            for e in scan.entries:
                value = previous.get(e.source)
                if value is not None:
                    try:
                        plugin.validate(e, value)
                    except ValueError:
                        value = None
                rows.append((resource, e.key, e.source, e.context, json.dumps(e.tokens), e.existing, value))
            db.executemany('INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, 0)', rows)
            db.executemany('INSERT OR IGNORE INTO glossary VALUES (?, ?, ?, ?, ?)',
                           [(plugin.game, plugin.language, TARGET, a, b) for a, b in scan.terms])
        return resource

    def entries(self, resource):
        with self.connect() as db:
            self.plugin(db, resource)
            return [dict(r) for r in db.execute("""
                SELECT key, source, context, existing, translation, revision FROM entries
                WHERE resource = ? ORDER BY rowid
            """, (resource,))]

    def glossary(self, resource):
        with self.connect() as db:
            plugin = self.plugin(db, resource)
            rows = db.execute("""
                SELECT game, language, target, source, translation FROM glossary
                WHERE language = ? AND target = ? AND game IN ('', ?) ORDER BY source, game
            """, (plugin.language, TARGET, plugin.game))
            return [dict(r) for r in rows]

    def save_term(self, resource, source, translation, shared=False):
        if not isinstance(source, str) or not isinstance(translation, str) or not source.strip() or not translation.strip():
            raise ValueError('术语需要原词和译名')
        with self.connect() as db:
            plugin = self.plugin(db, resource)
            db.execute('INSERT OR REPLACE INTO glossary VALUES (?, ?, ?, ?, ?)',
                       ('' if shared else plugin.game, plugin.language, TARGET, source.strip(), translation.strip()))

    def matching_terms(self, resource, entries):
        terms = {row['source']: row['translation'] for row in self.glossary(resource)}
        text = '\n'.join(row['source'] for row in entries)
        return [
            {'source': source, 'translation': value}
            for source, value in terms.items()
            if (re.search(r'(?<!\w)' + re.escape(source) + r'(?!\w)', text, re.IGNORECASE)
                if source.isascii() else source in text)
        ]

    def import_latale(self, path):
        legacy = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)
        try:
            legacy.execute('PRAGMA trusted_schema = OFF')
            terms = legacy.execute('SELECT source, translation FROM glossary').fetchall()
            texts = dict(legacy.execute('SELECT source, translation FROM texts WHERE translation IS NOT NULL'))
        finally:
            legacy.close()
        plugin = PLUGINS['latale-ldt']
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('INSERT OR IGNORE INTO glossary VALUES (?, ?, ?, ?, ?)',
                           [(plugin.game, plugin.language, TARGET, a, b) for a, b in terms])
            changed = 0
            rows = db.execute("""
                SELECT e.* FROM entries e JOIN resources r ON r.id = e.resource
                WHERE r.plugin = 'latale-ldt' AND e.translation IS NULL
            """).fetchall()
            for row in rows:
                value = texts.get(row['source'])
                if value is None:
                    continue
                try:
                    validate(plugin, row, value)
                except ValueError:
                    continue
                db.execute('UPDATE entries SET translation = ?, revision = revision + 1 WHERE resource = ? AND key = ?',
                           (value, row['resource'], row['key']))
                changed += 1
            return {'terms': len(terms), 'translations': changed}

    def translate(self, resource, keys, provider):
        with self.connect() as db:
            plugin = self.plugin(db, resource)
            if keys:
                unique = list(dict.fromkeys(keys))
                if len(unique) > 20:
                    raise ValueError('每次最多重译 20 条')
                rows = [db.execute('SELECT * FROM entries WHERE resource = ? AND key = ?', (resource, key)).fetchone()
                        for key in unique]
                if any(row is None for row in rows):
                    raise ValueError('选中的条目不属于当前资源')
            else:
                rows = db.execute("""
                    SELECT * FROM entries WHERE resource = ? AND translation IS NULL AND existing = ''
                    ORDER BY rowid LIMIT 20
                """, (resource,)).fetchall()
        if not rows:
            return 0
        groups = {}
        for row in rows:
            groups.setdefault(row['source'] if plugin.reuse_source and not keys else row['key'], []).append(row)
        first_rows = [group[0] for group in groups.values()]
        batch = {
            'version': 1, 'batchId': uuid.uuid4().hex, 'sourceLanguage': plugin.language,
            'targetLanguage': TARGET, 'game': plugin.game, 'glossary': self.matching_terms(resource, rows),
            'entries': [{'id': r['key'], 'source': r['source'], 'context': r['context'],
                         'protected': json.loads(r['tokens'])} for r in first_rows],
        }
        result = provider(batch)
        expected = {row['key'] for row in first_rows}
        if not isinstance(result, dict) or result.get('batchId') != batch['batchId']:
            raise ValueError('模型返回的批次 ID 不匹配')
        items = result.get('translations')
        if not isinstance(items, list):
            raise ValueError('模型未返回 translations 列表')
        translations = {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                raise ValueError('模型结果缺少有效条目 ID')
            key = item['id']
            if key not in expected or key in translations:
                raise ValueError('模型返回了未知或重复的条目 ID')
            translations[key] = item.get('translation')
        if set(translations) != expected:
            raise ValueError('模型遗漏了条目，本批未写入')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            updates = []
            for group, first in zip(groups.values(), first_rows, strict=True):
                value = translations[first['key']]
                targets = group
                if plugin.reuse_source and not keys:
                    targets = db.execute("""
                        SELECT * FROM entries WHERE resource = ? AND source = ? AND translation IS NULL
                    """, (resource, first['source'])).fetchall()
                    if not any(row['key'] == first['key'] and row['revision'] == first['revision'] for row in targets):
                        raise ValueError('翻译期间条目已更新，请刷新后重试')
                for row in targets:
                    validate(plugin, row, value)
                    updates.append((value, resource, row['key'], row['revision']))
            for update in updates:
                self.update(db, update)
        return len(updates)

    @staticmethod
    def update(db, update):
        result = db.execute("""
            UPDATE entries SET translation = ?, revision = revision + 1
            WHERE resource = ? AND key = ? AND revision = ?
        """, update)
        if result.rowcount != 1:
            raise ValueError('此译文已在另一个窗口更新，请刷新后重试')

    def edit(self, resource, key, translation, revision):
        with self.connect() as db:
            plugin = self.plugin(db, resource)
            row = db.execute('SELECT * FROM entries WHERE resource = ? AND key = ?', (resource, key)).fetchone()
            if row is None:
                raise ValueError('条目不存在')
            if not isinstance(translation, str):
                raise ValueError('译文必须是文本')
            value = translation if translation.strip() else None
            if value is not None:
                validate(plugin, row, value)
            self.update(db, (value or None, resource, key, revision))

    def export(self, resource):
        plugin, saved, values = self.export_inputs(resource)
        return plugin.write(saved['name'], saved['content'], values)

    def export_inputs(self, resource):
        with self.connect() as db:
            plugin = self.plugin(db, resource)
            saved = db.execute('SELECT name, content FROM resources WHERE id = ?', (resource,)).fetchone()
            values = dict(db.execute('SELECT key, translation FROM entries WHERE resource = ? AND translation IS NOT NULL',
                                     (resource,)).fetchall())
        if not values:
            raise ValueError('请先翻译或手动保存至少一条译文')
        return plugin, saved, values

    def settings(self):
        with self.connect() as db:
            return dict(db.execute('SELECT key, value FROM settings').fetchall())

    def configure(self, address, model):
        with self.connect() as db:
            db.executemany('INSERT OR REPLACE INTO settings VALUES (?, ?)', [('address', address), ('model', model)])
