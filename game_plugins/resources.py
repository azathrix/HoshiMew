"""Shared file and resource primitives used by game adapters and the editor."""

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


PRINTF = (
    r'%(?:%|(?:\d+\$)?[-+ #0]*(?:\d+|\*(?:\d+\$)?)?'
    r'(?:\.(?:\d*|\*(?:\d+\$)?))?(?:hh|ll|I32|I64|[hlLzjt])?[diouxXeEfFgGaAcCsSpn])'
)


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, payload: dict) -> None:
    if path.suffix.lower() != '.json':
        raise ValueError('输出文件需要使用 .json 扩展名')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(name):
    name = name.replace('\\', '/')
    if not name or any(
        p in ('', '.', '..')
        or p.endswith(('.', ' '))
        or re.search(r'[<>:"|?*\x00-\x1f]', p)
        or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?', p, re.I)
        for p in name.split('/')
    ):
        raise ValueError(f'资源路径无效：{name}')
    return name


@dataclass
class Leaf:
    reader: str
    group: str
    path: str
    data: bytes
    existing: bytes = b''


class Delivery:
    """Collect output paths and verify loose resources before publishing a build."""

    def __init__(self):
        self.payloads = {}

    @staticmethod
    def collect(collection, path, data):
        path = safe_path(path)
        if path in collection and collection[path] != data:
            raise ValueError(f'多个资源覆写了 {path}。请在条目列表忽略优先级较低的版本')
        collection[path] = data

    def write_text(self, asset, reader, source, previous, values):
        self.add(asset, asset['path'], reader.write(source, values))

    def add(self, asset, path, data):
        self.collect(self.payloads, path, data)

    def publish(self, delivery, cfg, fingerprints, progress):
        for name, data in self.payloads.items():
            target = delivery / safe_path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if target.read_bytes() != data:
                raise ValueError('回读失败：' + name)
