"""Assemble one delivery from a consistent snapshot. Publish after round-trip validation."""

import json
from dataclasses import asdict
from datetime import datetime
from latale_workbench.game_preview import spf_header
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from latale_workbench.formats import file_digest
from latale_workbench.preview_build import tool_call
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
        payloads, languages, overlays = {}, {}, {}

        def collect(collection, path, value):
            path = fmt.safe_path(path)
            if path in collection and collection[path] != value:
                raise ValueError(f'多个资源覆写了 {path}。请在条目列表忽略优先级较低的版本')
            collection[path] = value

        originals = {}
        for index, (r, values) in enumerate(by_asset.values()):
            progress(current='处理 ' + r['path'], done=index, total=len(by_asset) + 1)
            reader, path = r['reader'], r['path']
            project.message = '构建 ' + path
            source = project.blob(r['hash']).read_bytes()
            if fmt.digest(source) != r['hash']:
                raise ValueError('工程源资源指纹不匹配：' + path)
            if reader == 'lang':
                bucket = languages.setdefault(path.removesuffix('en_us.json') + 'zh_cn.json', {})
                previous = project.blob(r['existing_hash']).read_bytes() if r['existing_hash']!=fmt.digest(b'') else b''
                for key, value in fmt.READERS['lang'].localized(source, previous, values).items():
                    if key in bucket and value != bucket[key]:
                        raise ValueError(f'语言键冲突：{key}。请忽略其中一个来源或统一译名')
                    bucket[key] = value
                continue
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
            elif reader == 'ftb-lang':
                existing = (
                    project.blob(r['existing_hash']).read_bytes()
                    if r['existing_hash'] != fmt.digest(b'')
                    else b''
                )
                data = fmt.READERS[reader].localized(source, existing, values)
                path = path.replace('/lang/en_us', '/lang/zh_cn')
            elif reader == 'ldt':
                data = fmt.READERS[reader].write_table(path, source, values)
            else:
                data = fmt.READERS[reader].write(source, values)
            if cfg['game'] == 'latale' and r['container'].lower().endswith('.spf'):
                collect(overlays, path.upper(), data)
            else:
                if reader == 'ftb':
                    originals[path] = r['hash']
                elif reader == 'ftb-lang':
                    originals[path] = r['existing_hash'] if r['existing_hash'] != fmt.digest(b'') else None
                collect(payloads, path, data)

        progress(current='封装并回读构建产物', done=len(by_asset), total=len(by_asset) + 1)
        if cfg['game'] == 'minecraft':
            for path, values in languages.items():
                collect(payloads, path, fmt.READERS['lang'].write(b'', values))
            pack = {p: v for p, v in payloads.items() if p.startswith('assets/')}
            payloads = {p: v for p, v in payloads.items() if p not in pack}
            if pack:
                folder = delivery / 'resourcepacks'
                folder.mkdir()
                pack['pack.mcmeta'] = json.dumps(
                    {'pack': {'pack_format': int(cfg['packFormat']), 'description': cfg['name']}},
                    ensure_ascii=False,
                ).encode()
                archive = folder / 'localization-zh_cn.zip'
                with ZipFile(archive, 'w', ZIP_DEFLATED) as z:
                    for path, data in pack.items():
                        z.writestr(path, data)
                with ZipFile(archive) as z:
                    if z.testzip() or any(z.read(p) != v for p, v in pack.items()):
                        raise ValueError('资源包回读失败')

        for name, data in payloads.items():
            target = delivery / fmt.safe_path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if target.read_bytes() != data:
                raise ValueError('回读失败：' + name)

        if overlays:
            cvoice = next((name for name in fingerprints if name.casefold() == 'cvoice.spf'), 'CVOICE.SPF')
            official = fmt.source_file(cfg['game'], cvoice, root / cvoice)
            if not official.is_file() or file_digest(official) != fingerprints.get(cvoice):
                raise ValueError('构建需要扫描时对应的 CVOICE.SPF，请选择含原版 CVOICE.SPF 的游戏目录并扫描')
            patch = scratch / 'overlay'
            for path, data in overlays.items():
                target = patch / fmt.safe_path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            manifest = scratch / 'paths.txt'
            manifest.write_text('\n'.join(sorted(overlays)) + '\n', encoding='ascii')
            project.message = '写入并回读 CVOICE.SPF'
            archive = delivery / 'CVOICE.SPF'
            progress(current='打包 CVOICE.SPF')
            tool_call(fmt.native_tool('cvoice_overlay.exe'), official, patch, manifest, archive)
            progress(current='校验并解包回读 CVOICE.SPF')
            tool_call(fmt.native_tool('latale-spf.exe'), 'verify', archive)
            readback = scratch / 'readback'
            tool_call(fmt.native_tool('latale-spf.exe'), 'unpack', archive, '--output', readback)
            if any((readback / path).read_bytes() != value for path, value in overlays.items()):
                raise ValueError('SPF 解包回读失败')
            required = {'CVOICE.SPF', 'ROWID.SPF', 'BARY.SPF'}
            installed = {n.upper(): h for n, h in fingerprints.items() if n.upper() in required}
            if installed.keys() == required:
                (delivery / 'validation.json').write_text(
                    json.dumps(
                        dict(
                            originalHeader=asdict(spf_header(official)),
                            previewHeader=asdict(spf_header(archive)),
                            previewSha256=file_digest(archive),
                            installedSha256=installed,
                        )
                    ),
                    'utf8',
                )
        if cfg['game'] == 'minecraft':
            files = {
                f.relative_to(delivery).as_posix(): {'sha256': file_digest(f)}
                for f in delivery.rglob('*')
                if f.is_file()
            }
            for path, original in originals.items():
                files[path]['original'] = original
            (delivery / 'delivery.json').write_text(json.dumps(files, ensure_ascii=False), 'utf8')
        progress(current='发布已校验的构建产物', done=len(by_asset) + 1, total=len(by_asset) + 1)
        final = output / (output_name or datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:5])
        delivery.rename(final)
    project.last_output = str(final)
    with project.db() as db:
        db.execute("INSERT OR REPLACE INTO config VALUES ('lastBuild',?)", (final.name,))
    return f'构建完成 · {count} 个条目'
