"""HoshiMew SPF reader and CVOICE overlay writer.

The footer and directory use the Korean PC client's little-endian layout.
Each encrypted record starts its own ChaCha20 stream. Constant layout and
interoperability reference: latale-tools-rust v0.0.5, src/spf.
"""

import hashlib
import struct
from functools import lru_cache

import numpy as np

from ..resources import safe_path
from .game_preview import spf_header

RECORD = struct.Struct('<128sIII')
MASK64 = (1 << 64) - 1


def _xor(data, seed):
    # Process blocks in parallel, bounded independently of the archive size.
    result = bytearray(data)
    view = np.frombuffer(result, dtype=np.uint8)
    for pos in range(0, len(data), 1 << 20):
        chunk = view[pos : pos + (1 << 20)]
        count = (len(chunk) + 63) // 64
        initial = np.repeat(np.frombuffer(seed, dtype='<u4')[:, None], count, axis=1)
        initial[12] += np.arange(pos // 64, pos // 64 + count, dtype=np.uint32)
        words = initial.copy()
        for _ in range(10):
            for shift in (0, 1):
                for i in range(4):
                    a, b, c, d = (words[4 * j + (i + shift * j) % 4] for j in range(4))
                    for x, y, z, n in ((a, b, d, 16), (c, d, b, 12), (a, b, d, 8), (c, d, b, 7)):
                        x += y
                        z ^= x
                        z[:] = (z << n) | (z >> (32 - n))
        words += initial
        chunk ^= np.ascontiguousarray(words.T).view('u1').ravel()[: len(chunk)]
    return bytes(result)


@lru_cache(maxsize=1)
def _directory_mask():
    key = struct.pack('<QQ', 0xDEAD19A04810C68D, 0x2152E65FB7EF3972)
    seed = b'expand 32-byte k' + key * 2 + struct.pack('<4I', 0, 58, 0xFFFFFFC5, 0x4810C6B7)
    return np.frombuffer(_xor(bytes(RECORD.size), seed), dtype='u1')


def _directory(raw, encrypted):
    if not encrypted:
        return raw
    records = np.frombuffer(raw, dtype='u1').reshape(-1, RECORD.size)
    return (records ^ _directory_mask()).tobytes()


def _resource(data, offset, version):
    if not version & 0x80000000:
        return data
    size = len(data)
    address = offset << 32 | size
    salt = ((version - (1 << 32)) * 0x9E3779B97F4A7C15) & MASK64
    mixed = address ^ (((address >> 13) * 0xC6A4A7935BD1E995) & MASK64)
    base = 0xDEAD19A04810C68D
    key = (
        mixed ^ salt ^ base,
        (base + salt) ^ (mixed >> 32),
        ((mixed << 17) ^ base) + salt,
        (mixed + salt) ^ 0x4810C68DDEAD19A0,
    )
    seed = struct.pack(
        '<16s4Q4I',
        bytes.fromhex('4368206e67616e64546865205061636b'),
        *(v & MASK64 for v in key),
        mixed & 0xFFFFFFFF,
        offset,
        size ^ version,
        (0xDEAD19A0 + offset) & 0xFFFFFFFF,
    )
    return _xor(data, seed)


class Archive:
    def __init__(self, path):
        self.path = path
        self.header = spf_header(path)
        length = self.header.entries * RECORD.size
        if length > 256 * 1024**2:
            raise ValueError('SPF 索引过大')
        with path.open('rb') as stream:
            self.end = stream.seek(-length - RECORD.size, 2)
            self.records = _directory(stream.read(length), self.header.encrypted)
            self.footer = stream.read(RECORD.size)
        self.version = struct.unpack_from('<I', self.footer, RECORD.size - 4)[0]

    def members(self):
        for raw, offset, length, rid in RECORD.iter_unpack(self.records):
            if offset + length > self.end:
                raise ValueError('SPF 成员超出索引范围')
            name = raw.partition(b'\0')[0].decode('cp949', errors='replace').replace('\\', '/').upper()
            yield name, raw, offset, length, rid

    def read(self, stream, offset, length):
        stream.seek(offset)
        data = stream.read(length)
        if len(data) != length:
            raise ValueError('SPF 资源读取不完整')
        return _resource(data, offset, self.version)


def overlay(source, target, replacements):
    original = Archive(source)
    if original.header.file_id != 13:
        raise ValueError('CVOICE.SPF 文件编号应为 13')
    pending = dict(replacements)
    for name in pending:
        if not name.startswith('DATA/') or not name.isascii() or len(name) > 127 or safe_path(name) != name:
            raise ValueError('无效的 SPF 覆写路径：' + name)
    records = bytearray()
    expected = []
    seen = set()
    with source.open('rb') as src, target.open('xb') as out:

        def add(raw, data, encoded=False):
            offset = out.tell()
            if offset + len(data) > 0x7FFFFFFF:
                raise ValueError('CVOICE.SPF 超出单包容量')
            rid = 13 << 24 | (len(expected) + 1)
            payload = data if encoded else _resource(data, offset, original.version)
            out.write(payload)
            records.extend(RECORD.pack(raw, offset, len(data), rid))
            expected.append(hashlib.sha256(payload).digest())

        for name, raw, offset, size, rid in original.members():
            if name in seen or rid != (13 << 24 | (len(expected) + 1)):
                raise ValueError('原版 CVOICE.SPF 存在重复路径或不连续资源编号')
            seen.add(name)
            if name in pending:
                add(raw, pending.pop(name))
            elif out.tell() == offset:
                src.seek(offset)
                data = src.read(size)
                if len(data) != size:
                    raise ValueError('原件读取中断')
                add(raw, data, True)
            else:
                add(raw, original.read(src, offset, size))
        for name in sorted(pending):
            add(name.encode('ascii'), pending[name])
        out.write(_directory(records, original.header.encrypted))
        out.write(struct.pack('<I', len(records)) + original.footer[4:])
    check = Archive(target)
    if check.records != records or check.footer[4:] != original.footer[4:]:
        raise ValueError('SPF 目录回读不一致')
    with target.open('rb') as stream:
        for (name, _, offset, size, _), fingerprint in zip(check.members(), expected, strict=True):
            stream.seek(offset)
            if hashlib.sha256(stream.read(size)).digest() != fingerprint:
                raise ValueError('SPF 数据回读不一致')
            if name in replacements and check.read(stream, offset, size) != replacements[name]:
                raise ValueError('SPF 覆写回读不一致：' + name)
