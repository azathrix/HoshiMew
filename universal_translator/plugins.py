import json
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Protocol
from zipfile import ZIP_DEFLATED, ZipFile

from latale_workbench.formats import NUMBERS, TOKENS, replace_text, resource_tables, text_cells, verify_ldt_rewrite
from latale_workbench.workspace import validate_resource_translation


@dataclass(frozen=True)
class Entry:
    key: str
    source: str
    context: str
    tokens: tuple[str, ...] = ()
    existing: str = ''


@dataclass(frozen=True)
class Scan:
    entries: list[Entry]
    terms: list[tuple[str, str]]


class ReaderWriter(Protocol):
    name: str
    game: str
    language: str
    extensions: tuple[str, ...]
    help: str
    reuse_source: bool

    def scan(self, name: str, source: bytes) -> Scan: ...
    def validate(self, entry: Entry, translation: str) -> None: ...
    def write(self, name: str, source: bytes, translations: dict[str, str]) -> tuple[str, bytes]: ...


def latale_table(name, source):
    if name.lower().endswith('.ldt'):
        return name, source
    with TemporaryDirectory() as directory:
        path = Path(directory) / 'source.spf'
        path.write_bytes(source)
        tables = list(resource_tables(path, {'MAP_INFO'}))
    if len(tables) != 1:
        raise ValueError('SPF 中需要有一张 MAP_INFO.LDT')
    key, data = tables[0]
    return PurePosixPath(key).name, data


def cell_key(cell):
    return f'{cell.row_id}/{cell.column}/{cell.row}'


class Latale:
    name = '彩虹岛 LDT'
    game = 'latale'
    language = 'ko'
    extensions = ('.ldt', '.spf')
    help = '上传 MAP_INFO.LDT，或从解密后的 ROWID.SPF 读取地图名称。'
    reuse_source = True

    def scan(self, name, source):
        table, source = latale_table(name, source)
        fields = {'_Name'} if table.upper() == 'MAP_INFO.LDT' else None
        entries = [
            Entry(cell_key(cell), cell.text, f'{table} · {cell.row_id} · {cell.field}',
                  tuple(TOKENS.findall(cell.text) + NUMBERS.findall(cell.text)))
            for cell in text_cells(source, fields)
        ]
        return Scan(entries, [])

    def validate(self, entry, translation):
        validate_resource_translation(entry.source, translation, has_ldt=True, has_xml=False)

    def write(self, name, source, translations):
        table, source = latale_table(name, source)
        changes = [(cell, translations[cell_key(cell)]) for cell in text_cells(source)
                   if cell_key(cell) in translations]
        if len(changes) != len(translations):
            raise ValueError('有译文无法定位到 LDT 字段，请重新导入原件')
        output, _ = replace_text(source, iter(changes))
        verify_ldt_rewrite(source, output, {(cell.row, cell.column): value for cell, value in changes})
        return table, output


LANG_PATH = re.compile(r'assets/([a-z0-9_.-]+)/lang/en_us\.json')
MC_TOKENS = re.compile(r'%(?:\d+\$)?s|%%|§[0-9a-fk-or]|[\r\n]', re.IGNORECASE)


def minecraft_languages(source):
    with ZipFile(BytesIO(source)) as archive:
        names = set(archive.namelist())
        for path in sorted(names):
            match = LANG_PATH.fullmatch(path)
            if match is None:
                continue
            def read(member):
                if member not in names:
                    return {}
                if archive.getinfo(member).file_size > 4_000_000:
                    raise ValueError('模组的语言文件超过 4 MB')
                data = json.loads(archive.read(member).decode('utf-8-sig'))
                if not isinstance(data, dict) or any(not isinstance(v, str) for v in data.values()):
                    raise ValueError(f'无效的语言文件 {member}')
                return data

            yield match[1], read(path), read(path.removesuffix('en_us.json') + 'zh_cn.json')


class Minecraft:
    name = 'Minecraft 模组语言文件'
    game = 'minecraft'
    language = 'en'
    extensions = ('.jar', '.zip')
    help = '上传 Minecraft Java 1.20.1 模组 JAR。首版处理物品名和方块名。'
    reuse_source = False

    def scan(self, name, source):
        entries = []
        terms = {}
        for namespace, english, chinese in minecraft_languages(source):
            for key, value in english.items():
                if not key.startswith(('item.', 'block.')) or not value.strip():
                    continue
                existing = chinese.get(key, '')
                if existing.strip() and existing != value:
                    terms.setdefault(value, set()).add(existing)
                entries.append(Entry(f'{namespace}/{key}', value, key, tuple(MC_TOKENS.findall(value)),
                                     existing if existing.strip() else ''))
        return Scan(entries, [(word, next(iter(values))) for word, values in terms.items() if len(values) == 1])

    def validate(self, entry, translation):
        if tuple(MC_TOKENS.findall(translation)) != entry.tokens:
            raise ValueError('译文改动了 Minecraft 占位符、颜色标记或换行')

    def write(self, name, source, translations):
        entries = self.scan(name, source).entries
        languages = {}
        for entry in entries:
            if entry.key in translations:
                namespace, key = entry.key.split('/', 1)
                languages.setdefault(namespace, {})[key] = translations[entry.key]
        if sum(map(len, languages.values())) != len(translations):
            raise ValueError('有译文无法定位到 Minecraft 语言键，请重新导入原件')
        output = BytesIO()
        with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
            archive.writestr('pack.mcmeta', json.dumps({'pack': {'pack_format': 15, 'description': '本地翻译工作台'}},
                                                     ensure_ascii=False))
            for namespace, values in languages.items():
                archive.writestr(f'assets/{namespace}/lang/zh_cn.json',
                                 json.dumps(values, ensure_ascii=False, indent=2) + '\n')
        return f'{Path(name).stem}-zh_cn.zip', output.getvalue()


# Developers register another ReaderWriter here. The UI lists the registry automatically.
PLUGINS: dict[str, ReaderWriter] = {'latale-ldt': Latale(), 'minecraft-lang': Minecraft()}
