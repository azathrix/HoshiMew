"""Build reproducible, allowlisted plugin ZIPs from the two source trees."""

import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parent / 'registry'


def bundle(path):
    data = json.loads(path.read_text('utf8'))
    if path.parent.name != data['id']:
        raise ValueError('目录名与插件 ID 不一致')
    output = io.BytesIO()
    with ZipFile(output, 'w') as package:
        for name in ['plugin.json', *sorted(data.pop('files')), 'LICENSE']:
            if (
                Path(name).name != name
                or name not in ('LICENSE', 'plugin.json')
                and not name.endswith(('.py', '.json'))
            ):
                raise ValueError('仅允许显式列出的源码文件')
            source = ROOT.parent / name if name == 'LICENSE' else path.parent / name
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, source.read_text('utf8').encode('utf8'))
    raw = output.getvalue()
    return dict(data, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw)), raw


def build(check=False):
    def emit(name, content):
        dest = REPOSITORY / name
        if check:
            contents = dest.read_bytes()
            if name.endswith('.json'):
                contents = contents.replace(b'\r\n', b'\n')
            if contents != content:
                raise ValueError(f'{name} 与源码不一致，请重新生成插件包')
        else:
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(content)

    items = []
    for path in sorted(ROOT.glob('*/plugin.json')):
        entry, content = bundle(path)
        emit(entry['id'] + '.zip', content)
        items.append(entry)
    emit(
        'catalog.json',
        (json.dumps({'schema': 1, 'plugins': items}, ensure_ascii=False, indent=2) + '\n').encode(),
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    build(parser.parse_args().check)
