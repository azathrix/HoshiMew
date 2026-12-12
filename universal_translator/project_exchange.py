"""Portable, content-addressed translation results. No credentials or machine paths."""

import json
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from . import image_entries, picture_regions
from . import project_formats as fmt
from .project import VIEW

BUNDLE = 'translation-results.sqlite3'


def export_results(p, destination, report):
    folder = Path(destination)
    name = report.saved.get('exportName')
    if not name:
        from uuid import uuid4

        name = 'results-' + uuid4().hex[:12]
        report(exportName=name)
        with p.db() as db:
            report.checkpoint(db)
    final = folder / name / BUNDLE
    # The final directory is published atomically. Each job receives a unique folder.
    if not final.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as temp, p.db() as db:
            directory = Path(temp) / 'results'
            directory.mkdir()
            db.execute('BEGIN')
            where = VIEW + " AND a.reader!='image-text' AND e.target!='' AND e.status IN ('draft','approved')"
            total = db.execute('SELECT count(*)' + where).fetchone()[0]
            cfg = p.settings()
            with closing(sqlite3.connect(directory / BUNDLE)) as bundle:
                bundle.executescript("""
                    CREATE TABLE metadata(format TEXT, game TEXT);
                    CREATE TABLE translations(reader TEXT, grp TEXT, path TEXT, slot TEXT, source TEXT, target TEXT);
                    CREATE TABLE pictures(hash TEXT PRIMARY KEY, png BLOB);
                    CREATE TABLE image_text(source TEXT, target TEXT, original TEXT, translation TEXT, boxes TEXT,
                        PRIMARY KEY(source,target,original));
                    CREATE TABLE terms(source TEXT PRIMARY KEY, target TEXT);
                """)
                bundle.execute('INSERT INTO metadata VALUES (?,?)', ('translator-results-v1', cfg['game']))
                bundle.executemany(
                    'INSERT INTO terms VALUES (?,?)', db.execute('SELECT source,target FROM terms')
                )
                # Link text to both image hashes so it cannot be attached to a different revision.
                bundle.executemany(
                    'INSERT OR IGNORE INTO image_text VALUES (?,?,?,?,?)',
                    db.execute(
                        """SELECT p.source,p.target,t.source,t.target,l.boxes FROM image_labels l
                       JOIN entries p ON p.id=l.parent JOIN entries t ON t.id=l.entry JOIN assets a ON a.id=t.asset
                       WHERE a.active AND p.active AND t.active AND p.target!='' AND p.status IN ('draft','approved')
                       AND t.target!='' AND t.status IN ('draft','approved')"""
                    ),
                )
                rows = db.execute(
                    'SELECT a.reader,a.grp,a.path,e.slot,e.source,e.target' + where + ' ORDER BY a.id,e.id'
                )
                done = 0
                pictures = set()
                while batch := rows.fetchmany(1000):
                    report(current='导出 · ' + batch[0]['path'], done=done, total=total)
                    for row in batch:
                        key = row['target']
                        if fmt.READERS[row['reader']].kind == 'image' and key not in pictures:
                            raw = p.blob(key).read_bytes()
                            if fmt.digest(raw) != key:
                                raise ValueError('工程译图指纹不符')
                            bundle.execute('INSERT INTO pictures VALUES (?,?)', (key, raw))
                            pictures.add(key)
                    bundle.executemany('INSERT INTO translations VALUES (?,?,?,?,?,?)', batch)
                    done += len(batch)
                bundle.commit()
            report(current='发布成果库', done=total, total=total)
            directory.rename(final.parent)
    report.progress['output'] = str(final.parent)
    return '成果已导出 · ' + str(final)


def bundle_info(path):
    if not path or not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'").fetchone():
            return None
        if not {'format', 'game'} <= {r[1] for r in db.execute('PRAGMA table_info(metadata)')}:
            return None
        return db.execute("SELECT game FROM metadata WHERE format='translator-results-v1'").fetchone()


def restore_labels(db, old, parent, original, target, size):
    names, targets, boxes = [], [], []
    for name, value, raw in old.execute(
        'SELECT original,translation,boxes FROM image_text WHERE source=? AND target=?', (original, target)
    ):
        if not isinstance(name, str) or not isinstance(value, str) or not isinstance(raw, str):
            raise TypeError('成果库的图片文字格式无效')
        fmt.validate('image-text', name, value)
        rects = json.loads(raw)
        if (
            not isinstance(rects, list)
            or not rects
            or any(
                not isinstance(r, list)
                or len(r) != 4
                or not all(type(x) is int for x in r)
                or not (0 <= r[0] < r[2] <= size[0] and 0 <= r[1] < r[3] <= size[1])
                for r in rects
            )
        ):
            raise ValueError('成果库的图片文字坐标无效')
        names.append(name)
        targets.append(value)
        boxes.append(rects)
    if names:
        image_entries.publish(
            db,
            parent,
            {
                'source': original,
                'names': names,
                'targets': targets,
                'boxes': boxes,
                'count': len(names),
                'kind': 'ui',
                'quality': '来自同一原图与译图的成果库',
            },
        )
    return len(names)


def import_results(p, source, report):
    saved = report.saved if report else {}
    cursor = saved.get('cursor', 0)
    texts, pictures = saved.get('texts', 0), saved.get('pictures', 0)
    skipped = dict(saved.get('skipped', {}))
    fingerprint = [str(source), source.stat().st_size, source.stat().st_mtime_ns]
    if saved.get('fingerprint', fingerprint) != fingerprint:
        raise ValueError('中断后成果库已更改，请新建导入任务')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as old, p.db() as db:
        old.execute('PRAGMA trusted_schema=OFF')
        old.execute('BEGIN')
        has_labels = old.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_text'"
        ).fetchone()
        total = old.execute('SELECT count(*) FROM translations').fetchone()[0]
        if not db.execute('SELECT 1 FROM assets WHERE active=1 LIMIT 1').fetchone():
            raise ValueError('请先扫描工程资源')
        rows = old.execute('SELECT rowid,* FROM translations WHERE rowid>? ORDER BY rowid', (cursor,))
        while batch := rows.fetchmany(500):
            db.execute('BEGIN IMMEDIATE')
            for cursor, reader, group, path, slot, original, target in batch:
                row = db.execute(
                    """SELECT e.id,e.source,e.target,e.status FROM assets a JOIN entries e ON e.asset=a.id
                    WHERE a.reader=? AND a.grp=? AND a.path=? AND e.slot=? AND a.active=1 AND e.active=1""",
                    (reader, group, path, slot),
                ).fetchone()
                region = None
                if not row and reader == 'png' and slot.startswith('region/'):
                    region = db.execute(
                        """SELECT e.id,e.asset,e.source,e.status FROM assets a JOIN entries e ON e.asset=a.id
                        WHERE a.reader=? AND a.grp=? AND a.path=? AND e.slot='image' AND a.active=1 AND e.active=1""",
                        (reader, group, path),
                    ).fetchone()
                    if region:
                        try:
                            rendered = picture_regions.crop(p.blob(region['source']).read_bytes(), slot)
                            matches = fmt.digest(rendered) == original
                        except ValueError:
                            matches = False
                else:
                    matches = row and row['source'] == original
                reason = ''
                if not (region or row) or not matches:
                    reason = '未匹配当前源条目'
                elif row and (row['target'] or row['status'] not in ('missing', 'changed')):
                    reason = '已有结果或已忽略'
                if not reason and fmt.READERS[reader].kind == 'image':
                    blob = old.execute('SELECT png FROM pictures WHERE hash=?', (target,)).fetchone()
                    if not blob or fmt.digest(blob[0]) != target:
                        raise ValueError('成果库内译图指纹不符')
                    with (
                        Image.open(BytesIO(blob[0])) as image,
                        Image.open(BytesIO(rendered) if region else p.blob(original)) as src,
                    ):
                        if image.format != 'PNG' or image.size != src.size:
                            raise ValueError('成果库内译图格式或尺寸不匹配')
                        image.load()
                        size = image.size
                    if region:
                        try:
                            picture_regions.insert_region(db, p, region, slot)
                        except ValueError as exc:
                            reason = str(exc)
                        if not reason:
                            row = db.execute(
                                'SELECT id FROM entries WHERE asset=? AND slot=?', (region['asset'], slot)
                            ).fetchone()
                    if not reason:
                        p.put(blob[0])
                        if reader == 'png' and has_labels:
                            texts += restore_labels(db, old, row['id'], original, target, size)
                        pictures += 1
                elif not reason:
                    try:
                        fmt.validate(reader, original, target)
                        texts += 1
                    except ValueError:
                        reason = '译文格式校验失败'
                if reason:
                    skipped[reason] = skipped.get(reason, 0) + 1
                else:
                    db.execute(
                        "UPDATE entries SET target=?,status='draft',rev=rev+1 WHERE id=?", (target, row['id'])
                    )
            if report:
                report(
                    current=path,
                    done=cursor,
                    total=total,
                    cursor=cursor,
                    texts=texts,
                    pictures=pictures,
                    skipped=skipped.copy(),
                    fingerprint=fingerprint,
                )
                report.checkpoint(db)
            db.commit()
        db.executemany(
            'INSERT OR IGNORE INTO terms VALUES (?,?)', old.execute('SELECT source,target FROM terms')
        )
    return f'成果导入完成 · 复用 {texts:,} 条译文、{pictures} 张译图'
