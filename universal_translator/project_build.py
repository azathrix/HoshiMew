"""Assemble one delivery from a consistent snapshot. Publish after round-trip validation."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from game_plugins.resources import Delivery, file_digest
from . import project_formats as fmt
from .project import VIEW
from . import picture_regions


def build(project, report=None, output_name=None):
    def progress(**changes):
        if report:
            report(**changes)

    progress(current='读取工程译文快照', total=0, done=0)
    cfg = project.settings()
    root = Path(cfg['source'])
    strict = cfg['review'] == 'required'
    with project.db() as db:
        db.execute('BEGIN')
        rows = db.execute(
            'SELECT a.id,a.path,a.reader,a.container,a.hash,a.existing_hash,e.slot,e.target'
            + VIEW
            + " AND a.reader!='image-text' AND e.target!='' AND e.status IN ('approved'"
            + (')' if strict else ",'draft')")
            + ' ORDER BY a.id,e.id'
        )
        by_asset = {}
        count = 0
        for r in rows:
            if r['id'] not in by_asset:
                by_asset[r['id']] = (r, {})
            by_asset[r['id']][1][r['slot']] = r['target']
            count += 1
            if count % 5000 == 0:
                progress(current=f'读取构建快照 · {count:,} 个条目')
        fingerprints = dict(db.execute('SELECT path,hash FROM containers'))
    if not by_asset:
        raise ValueError('没有可打包的译文或译图' + ('，请先通过校对' if strict else ''))
    changed_sources = {r['container'] for r, _ in by_asset.values()}
    for relative in sorted(changed_sources):
        progress(current='核对来源指纹 · ' + relative)
        file = root / relative if root.is_dir() else root
        file = fmt.source_file(cfg['game'], relative, file)
        if not file.is_file() or file_digest(file) != fingerprints.get(relative):
            raise ValueError(f'来源已更新，请先扫描：{relative}')
    output = project.root / 'builds'
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=output, prefix='.work-') as temp:
        scratch = Path(temp)
        delivery = scratch / 'delivery'
        delivery.mkdir()
        adapter = fmt.ADAPTERS.get(cfg['game'])
        bundle = adapter.delivery() if adapter else Delivery()
        for index, (r, values) in enumerate(by_asset.values()):
            progress(current='处理 ' + r['path'], done=index, total=len(by_asset) + 1)
            reader, path = r['reader'], r['path']
            project.message = '构建 ' + path
            source = project.blob(r['hash']).read_bytes()
            if fmt.digest(source) != r['hash']:
                raise ValueError('工程源资源指纹不匹配：' + path)
            if fmt.READERS[reader].kind == 'image':

                def translated_image(key):
                    raw = project.blob(key).read_bytes()
                    if fmt.digest(raw) != key:
                        raise ValueError('译图指纹不匹配')
                    return raw

                data = (
                    picture_regions.assemble(source, values, translated_image)
                    if reader == 'png'
                    else fmt.READERS[reader].write(
                        source, {k: translated_image(v) for k, v in values.items()}
                    )
                )
                bundle.add(r, path, data)
            else:
                previous = (
                    project.blob(r['existing_hash']).read_bytes()
                    if r['existing_hash'] != fmt.digest(b'') else b''
                )
                bundle.write_text(r, fmt.READERS[reader], source, previous, values)

        progress(current='封装并回读构建产物', done=len(by_asset), total=len(by_asset) + 1)
        bundle.publish(delivery, cfg, fingerprints, progress)
        progress(current='发布已校验的构建产物', done=len(by_asset) + 1, total=len(by_asset) + 1)
        final = output / (output_name or datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:5])
        delivery.rename(final)
    project.last_output = str(final)
    with project.db() as db:
        db.execute("INSERT OR REPLACE INTO config VALUES ('lastBuild',?)", (final.name,))
    return f'构建完成 · {count} 个条目'
