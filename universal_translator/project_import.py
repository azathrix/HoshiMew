"""Reuse verified translations from both earlier local workbench databases."""

import json
import sqlite3
from io import BytesIO

from PIL import Image
from contextlib import closing
from pathlib import Path, PurePosixPath

from . import project_formats as fmt
from . import project_exchange as exchange


def inputs(path, game):
    if path.is_file():
        return path, None, None
    if (path / exchange.BUNDLE).is_file():
        return path / exchange.BUNDLE, None, None
    database = path / 'workspace.sqlite3'
    if game == 'latale':
        for manifest, folder in [
            ('images/image-patch-validation.json', 'images/patches'),
            ('image-patch-validation.json', 'patches'),
            ('image-validation.json', 'image-patches'),
            ('validation.json', 'patches'),
        ]:
            report, patches = path / manifest, path / folder
            if report.is_file() and patches.is_dir():
                if not all(f.resolve().is_relative_to(path) for f in (report, patches)):
                    raise ValueError('图片清单或成品目录超出所选位置')
                return database if database.is_file() else None, report, patches
    if database.is_file():
        return database, None, None
    raise ValueError('请选择含 workspace.sqlite3 或已验收图片清单的旧版本目录')


def resolve_source(p, location):
    if not str(location).strip():
        raise ValueError('请选择旧成果位置')
    path = Path(location).resolve(strict=True)
    game = p.settings()['game']
    releases = path / 'releases'
    if game == 'latale' and releases.is_dir():
        with p.db() as db:
            fingerprint = db.execute(
                "SELECT hash FROM containers WHERE path='ROWID.SPF' COLLATE NOCASE"
            ).fetchone()
        matches = []
        for report in sorted(releases.glob('*/source-verification.json')):
            if not report.resolve().is_relative_to(path):
                continue
            digest = json.loads(report.read_text('utf-8-sig')).get('encryptedSha256')
            if fingerprint and digest == fingerprint[0]:
                matches.append(report.parent.resolve())
        if len(matches) != 1:
            raise ValueError('未找到唯一匹配当前 ROWID.SPF 的版本，请先扫描，或直接选择具体版本目录')
        path = matches[0]
    database, manifest, patches = inputs(path, game)
    if database and database.resolve() == p.path:
        raise ValueError('请选择旧工作台数据库或导出的成果库')
    bundle = exchange.bundle_info(database)
    if bundle and bundle[0] != game:
        raise ValueError('此成果库属于其他游戏')
    return dict(
        bundle=bool(bundle),
        path=str(path),
        database=str(database or ''),
        manifest=str(manifest or ''),
        patches=str(patches or ''),
    )


def text_memory(old, cfg):
    old.execute('PRAGMA trusted_schema=OFF')
    tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if {'texts', 'locations', 'glossary'} <= tables and cfg['game'] == 'latale':
        memory = {
            s: t for s, t in old.execute('SELECT source,translation FROM texts WHERE translation IS NOT NULL')
        }
        terms = old.execute('SELECT source,translation FROM glossary')

        def candidate(row):
            return memory.get(row['source']) if row['reader'] == 'ldt' else None
    elif {'entries', 'resources', 'glossary'} <= tables:
        plugin = 'latale-ldt' if cfg['game'] == 'latale' else 'minecraft-lang'
        translations = old.execute(
            """SELECT r.name,e.key,e.source,e.translation FROM entries e
            JOIN resources r ON e.resource=r.id WHERE r.plugin=? AND e.translation IS NOT NULL ORDER BY e.rowid""",
            (plugin,),
        )
        memory = {}
        for name, key, source, target in translations:
            if plugin == 'latale-ldt':
                table = 'MAP_INFO.LDT' if name.lower().endswith('.spf') else name.upper()
                memory[(table, key.split('/')[0], source)] = target
            else:
                memory[(key, source)] = target

        def candidate(row):
            if row['reader'] == 'ldt':
                return memory.get(
                    (PurePosixPath(row['path']).name.upper(), row['slot'].split('/')[0], row['source'])
                )
            if row['reader'] == 'lang':
                namespace = fmt.LANG.fullmatch(row['path'])[1]
                return memory.get((namespace + '/' + row['slot'], row['source']))

        terms = old.execute(
            "SELECT source,translation FROM glossary WHERE game=? AND target='zh-Hans'", (cfg['game'],)
        )
    else:
        raise ValueError('未识别出与当前游戏匹配的旧翻译数据库')
    return candidate, terms


def restore_image(p, db, patches, asset):
    name = fmt.safe_path(asset['file'])
    archive, member = name.split('/', 1)
    group = archive.upper().removesuffix('.SPF') + '.SPF'
    row = db.execute(
        """SELECT e.* FROM assets a JOIN entries e ON e.asset=a.id
        WHERE a.active=1 AND e.active=1 AND a.reader='png' AND a.grp=? COLLATE NOCASE
        AND a.path=? COLLATE NOCASE AND e.slot='image'""",
        (group, member),
    ).fetchone()
    if not row:
        return '未扫描到对应图片'
    if row['source'] != asset['sourceSha256']:
        return '原图版本不同'
    if row['target'] or row['status'] not in ('missing', 'changed'):
        return '工程已有结果或已忽略'
    file = (patches / name).resolve()
    if not file.is_relative_to(patches.resolve()):
        raise ValueError('图片文件超出所选目录')
    if not file.is_file():
        return '缺少成品 PNG'
    data = file.read_bytes()
    if fmt.digest(data) != asset['outputSha256']:
        return '译图指纹不符'
    with Image.open(BytesIO(data)) as image, Image.open(p.blob(row['source'])) as original:
        if image.format != 'PNG' or image.size != original.size or list(image.size) != asset['size']:
            return '译图格式或尺寸不符'
        image.load()
    db.execute("UPDATE entries SET target=?,status='draft',rev=rev+1 WHERE id=?", (p.put(data), row['id']))
    return ''


def import_workspace(p, source, report=None):
    path = Path(source).resolve(strict=True)
    cfg = p.settings()
    database, manifest, patches = inputs(path, cfg['game'])
    if database and (
        database.resolve() == p.path or (path.is_dir() and not database.resolve().is_relative_to(path))
    ):
        raise ValueError('请选择旧工作台数据库')
    bundle = exchange.bundle_info(database)
    if bundle:
        if bundle[0] != cfg['game']:
            raise ValueError('此成果库属于其他游戏')
        return exchange.import_results(p, database, report)
    saved = report.saved if report else {}
    texts, pictures = saved.get('texts', 0), saved.get('pictures', 0)
    cursor, image_index = saved.get('cursor', 0), saved.get('imageIndex', 0)
    checked_count = saved.get('done', 0)
    skipped = dict(saved.get('skipped', {}))

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    def progress(db, current):
        if report:
            report(
                current=current,
                done=checked_count,
                total=total,
                texts=texts,
                pictures=pictures,
                cursor=cursor,
                imageIndex=image_index,
                skipped=dict(skipped),
            )
            report.checkpoint(db)

    assets = []
    if manifest:
        document = json.loads(manifest.read_text('utf-8-sig'))
        assets = document.get('assets', document.get('images'))
        if not isinstance(assets, list):
            raise ValueError('无法识别此图片验收清单')
    fingerprint = [[f.stat().st_size, f.stat().st_mtime_ns] for f in (database, manifest) if f]
    if saved.get('fingerprint', fingerprint) != fingerprint:
        raise ValueError('旧成果在中断后发生变化，请重新发起导入')
    where = """ FROM entries e JOIN assets a ON a.id=e.asset WHERE e.active=1 AND a.active=1
        AND a.reader IN ('ldt','lang') AND e.target='' AND e.status IN ('missing','changed') AND e.id>?"""
    with p.db() as db:
        if not db.execute('SELECT 1 FROM assets WHERE active=1 LIMIT 1').fetchone():
            raise ValueError('请先扫描游戏来源，再导入旧翻译成果')
        total = checked_count + len(assets) - image_index
        if database:
            total += db.execute('SELECT count(*)' + where, (cursor,)).fetchone()[0]
        if report:
            report(current='读取旧翻译成果', total=total, fingerprint=fingerprint)
        if database:
            with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as old:
                candidate, terms = text_memory(old, cfg)
                db.executemany('INSERT OR IGNORE INTO terms VALUES (?,?)', terms)
                db.commit()
                checked = {}
                while True:
                    db.execute('BEGIN IMMEDIATE')
                    rows = db.execute(
                        'SELECT e.id,e.slot,e.source,a.path,a.reader' + where + ' ORDER BY e.id LIMIT 4000',
                        (cursor,),
                    ).fetchall()
                    if not rows:
                        db.commit()
                        break
                    values = []
                    for row in rows:
                        target = candidate(row)
                        if not target:
                            skip('无匹配旧译文')
                            continue
                        key = (row['reader'], row['source'], target)
                        if key not in checked:
                            try:
                                fmt.validate(*key)
                                checked[key] = True
                            except ValueError:
                                checked[key] = False
                        if checked[key]:
                            values.append((target, row['id']))
                        else:
                            skip('译文格式校验失败')
                    db.executemany("UPDATE entries SET target=?,status='draft',rev=rev+1 WHERE id=?", values)
                    texts += len(values)
                    cursor = rows[-1]['id']
                    checked_count += len(rows)
                    progress(db, rows[-1]['path'])
                    db.commit()
        for i in range(image_index, len(assets)):
            asset = assets[i]
            db.execute('BEGIN IMMEDIATE')
            reason = restore_image(p, db, patches, asset)
            if reason:
                skip(reason)
            else:
                pictures += 1
            checked_count += 1
            image_index = i + 1
            progress(db, asset['file'])
            db.commit()
    return f'旧成果导入完成 · 复用 {texts:,} 条译文、{pictures} 张译图'
