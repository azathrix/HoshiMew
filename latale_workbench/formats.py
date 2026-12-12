import hashlib
import json
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath


SOURCE_ENCODING = 'cp949'
OUTPUT_ENCODING = 'gbk'
DEFAULT_CONFIG = Path(__file__).resolve().with_name('TranslateConfig.json')
DEFAULT_CONFIG_SETTING = '@bundled'
DATA_OFFSET = 8716
SPF_ENTRY = struct.Struct('<128sIIH2x')
# The current Korean client sets the high version bit on encrypted SPF archives.
SPF_ENCRYPTED = 0x80000000
HANGUL = re.compile(r'[\u1100-\u11ff\u3131-\u318e\ua960-\ua97f\uac00-\ud7ff]')
KANA = re.compile(r'[\u3041-\u3096\u30a1-\u30fa]+')
NUMBERS = re.compile(r'\d+(?:[.,]\d+)*(?:[%％])?')
PRINTF = (r'%(?:%|(?:\d+\$)?[-+ #0]*(?:\d+|\*(?:\d+\$)?)?'
          r'(?:\.(?:\d*|\*(?:\d+\$)?))?(?:hh|ll|I32|I64|[hlLzjt])?[diouxXeEfFgGaAcCsSpn])')
LEVEL = r'(?i:[us]?lv)'
TOKENS = re.compile(
    rf'(?:(?<![A-Za-z0-9])|(?<=\\[nrt])){LEVEL}\.?[ \t]*(?:[0-9]+|{PRINTF})(?:\.(?![0-9]))?'
    rf'|{PRINTF}(?:{LEVEL}(?![A-Za-z]))?|%'
    r'|\{\d+(?:[^{}]*)\}|\\+[nrt]|\r\n|[\x00-\x1f]'
    r'|CHORD-[A-G](?:#|b)?[Mm]?(?![A-Za-z])'
)


@dataclass(frozen=True, slots=True)
class TextCell:
    row: int
    row_id: int
    column: int
    field: str
    offset: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class LdtLayout:
    names: tuple[str, ...]
    types: tuple[int, ...]
    rows: int


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def ldt_layout(data: bytes) -> LdtLayout:
    if len(data) < DATA_OFFSET:
        raise ValueError('LDT 文件头不完整')
    columns, rows = struct.unpack_from('<II', data, 4)
    if columns > 128:
        raise ValueError(f'LDT 字段数超出范围（{columns}）')
    types = struct.unpack_from(f'<{columns}I', data, 8204)
    if any(kind not in (1, 2, 3, 4) for kind in types):
        raise ValueError('LDT 含有未知字段类型')
    min_row_size = 4 + sum(2 if kind == 1 else 4 for kind in types)
    if rows > (len(data) - DATA_OFFSET) // min_row_size:
        raise ValueError('LDT 行数超出文件大小')
    names = tuple(data[start:start + 64].split(b'\0', 1)[0].decode(SOURCE_ENCODING).strip()
                  for start in range(12, 12 + columns * 64, 64))
    return LdtLayout(names, types, rows)


def ldt_string_spans(data: bytes, layout: LdtLayout) -> Iterator[tuple[int, int, int, int, int]]:
    """Walk rows without interpreting text bytes from either client encoding."""
    offset = DATA_OFFSET
    try:
        for row in range(layout.rows):
            row_id, = struct.unpack_from('<I', data, offset)
            offset += 4
            for column, kind in enumerate(layout.types):
                if kind != 1:
                    offset += 4
                    continue
                size, = struct.unpack_from('<H', data, offset)
                end = offset + 2 + size
                if end > len(data):
                    raise ValueError('LDT 字符串超出文件大小')
                yield row, row_id, column, offset, end
                offset = end
    except struct.error as error:
        raise ValueError('LDT 数据行不完整') from error
    if offset > len(data):
        raise ValueError('LDT 数据行超出文件大小')


def text_cells(data: bytes, fields: set[str] | None = None) -> Iterator[TextCell]:
    """Read Korean text cells and record their offsets in the original bytes."""
    layout = ldt_layout(data)
    for row, row_id, column, offset, end in ldt_string_spans(data, layout):
        name = layout.names[column]
        if end == offset + 2 or (fields is not None and name not in fields):
            continue
        raw = data[offset + 2:end]
        if raw.isascii():
            continue
        try:
            text = raw.decode(SOURCE_ENCODING)
        except UnicodeDecodeError as error:
            raise ValueError(f'行 ID {row_id} 字段 {name} 无法按 CP949 解码') from error
        if HANGUL.search(text):
            yield TextCell(row, row_id, column, name, offset, end, text)


def replace_text(data: bytes, changes: Iterator[tuple[TextCell, str]]) -> tuple[bytes, int]:
    output = bytearray()
    offset = 0
    count = 0
    for cell, translation in changes:
        encoded = translation.encode(OUTPUT_ENCODING)
        output.extend(data[offset:cell.offset])
        output.extend(struct.pack('<H', len(encoded)))
        output.extend(encoded)
        offset = cell.end
        count += 1
    if not count:
        return data, count
    output.extend(data[offset:])
    return bytes(output), count


def verify_ldt_rewrite(original: bytes, output: bytes, translations: dict[tuple[int, int], str]) -> None:
    layout = ldt_layout(original)
    if output[:DATA_OFFSET] != original[:DATA_OFFSET]:
        raise ValueError('译文 LDT 表头或字段类型发生变化')
    previous_original = previous_output = DATA_OFFSET
    applied = 0
    pairs = zip(ldt_string_spans(original, layout), ldt_string_spans(output, layout), strict=True)
    for before, after in pairs:
        row, row_id, column, start, end = before
        if before[:3] != after[:3]:
            raise ValueError(f'译文 LDT 行 ID 或字段位置发生变化（原行 ID {row_id}）')
        output_start, output_end = after[3:]
        if original[previous_original:start] != output[previous_output:output_start]:
            raise ValueError(f'译文 LDT 改动了非文本数据（行 ID {row_id}）')
        translation = translations.get((row, column))
        if translation is None:
            expected = original[start + 2:end]
        else:
            expected = translation.encode(OUTPUT_ENCODING)
            applied += 1
        if output[output_start + 2:output_end] != expected:
            raise ValueError(f'译文 LDT 字符串不匹配（行 ID {row_id}，字段 {layout.names[column]}）')
        previous_original, previous_output = end, output_end
    if original[previous_original:] != output[previous_output:] or applied != len(translations):
        raise ValueError('译文 LDT 文件尾或字段覆盖范围不匹配')


def resource_tables(source: Path, tables: set[str] | None = None) -> Iterator[tuple[str, bytes]]:
    """Read LDT files from an unpacked folder, individual LDT, or SPF index."""
    def selected(path: PurePosixPath) -> bool:
        return path.suffix.lower() == '.ldt' and (tables is None or path.stem.upper() in tables)

    if source.is_dir():
        for path in sorted(source.rglob('*')):
            relative = PurePosixPath(path.relative_to(source).as_posix())
            if path.is_file() and not path.is_symlink() and selected(relative):
                yield relative.as_posix(), path.read_bytes()
    elif source.is_file() and selected(PurePosixPath(source.name)):
        yield source.name, source.read_bytes()
    elif source.is_file() and source.suffix.lower() == '.spf':
        with source.open('rb') as stream:
            end = stream.seek(0, 2)
            footer = end - SPF_ENTRY.size
            if footer < 0:
                raise ValueError('SPF 文件尾不完整')
            stream.seek(footer)
            trailer = stream.read(SPF_ENTRY.size)
            if len(trailer) != SPF_ENTRY.size:
                raise ValueError('SPF 文件尾不完整')
            index_size, = struct.unpack_from('<I', trailer)
            version, = struct.unpack_from('<I', trailer, SPF_ENTRY.size - 4)
            index = footer - index_size
            if index < 0 or index_size % SPF_ENTRY.size:
                raise ValueError('SPF 目录长度无效')
            if version & SPF_ENCRYPTED:
                raise ValueError(f'{source.name} 使用新版加密 SPF 格式。请选择解密后的 SPF 或同版解包 LDT 目录。')
            stream.seek(index)
            entries = stream.read(index_size)
            if len(entries) != index_size:
                raise ValueError('SPF 目录不完整')
            seen = set()
            for number, (raw_name, offset, length, _) in enumerate(SPF_ENTRY.iter_unpack(entries), 1):
                try:
                    name = raw_name.split(b'\0', 1)[0].decode(SOURCE_ENCODING).replace('\\', '/')
                except UnicodeDecodeError as error:
                    raise ValueError(f'{source.name} 的 SPF 目录第 {number} 条文件名无法解码') from error
                path = PurePosixPath(name)
                if not selected(path):
                    continue
                if (path.is_absolute() or '..' in path.parts or any(
                    PureWindowsPath(part).drive or re.search(r'[<>:"|?*\x00-\x1f]', part)
                    or part.endswith((' ', '.')) or re.fullmatch(
                        r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', part.split('.')[0], re.I)
                    for part in path.parts
                )):
                    raise ValueError(f'SPF 内部路径无效（{name}）')
                if offset + length > index or path.as_posix().casefold() in seen:
                    raise ValueError(f'SPF 目录条目无效（{name}）')
                seen.add(path.as_posix().casefold())
                stream.seek(offset)
                data = stream.read(length)
                if len(data) != length:
                    raise ValueError(f'SPF 内部文件不完整（{name}）')
                yield path.as_posix(), data
    else:
        if source.is_file() and source.suffix.lower() == '.ldt':
            return
        raise ValueError('请选择 SPF、LDT 或解包后的 LDT 目录')


def read_config(path: Path | None) -> dict[str, set[str]] | None:
    if path is None:
        return None

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'字段配置中重复定义了 {key!r}')
            result[key] = value
        return result

    try:
        payload = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_keys)
    except json.JSONDecodeError as error:
        raise ValueError(f'字段配置 JSON 第 {error.lineno} 行第 {error.colno} 列格式有误') from error
    if not isinstance(payload, dict) or type(payload.get('version')) is not int or payload['version'] != 1:
        raise ValueError('字段配置需要 version 为 1')
    tables = payload.get('tables')
    if not isinstance(tables, dict) or not tables:
        raise ValueError('字段配置需要非空的 tables 对象')
    config = {}
    for name, fields in tables.items():
        table = name.strip().upper()
        if not table or table in config:
            raise ValueError(f'字段配置中有空白或重复的表名 {name!r}')
        if not isinstance(fields, list) or not fields or any(
            not isinstance(field, str) or not field.strip() or field != field.strip() for field in fields
        ):
            raise ValueError(f'{name} 需要一个非空的字段名称数组')
        if len(set(fields)) != len(fields):
            raise ValueError(f'{name} 有重复的字段名称')
        config[table] = set(fields)
    return config
