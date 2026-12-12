from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from universal_translator.plugins import Entry, Scan
from .formats import NUMBERS, TOKENS, replace_text, resource_tables, text_cells, verify_ldt_rewrite
from .workspace import validate_resource_translation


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
            Entry(
                cell_key(cell),
                cell.text,
                f'{table} · {cell.row_id} · {cell.field}',
                tuple(TOKENS.findall(cell.text) + NUMBERS.findall(cell.text)),
            )
            for cell in text_cells(source, fields)
        ]
        return Scan(entries, [])

    def validate(self, entry, translation):
        validate_resource_translation(entry.source, translation, has_ldt=True, has_xml=False)

    def write(self, name, source, translations):
        table, source = latale_table(name, source)
        changes = [
            (cell, translations[cell_key(cell)])
            for cell in text_cells(source)
            if cell_key(cell) in translations
        ]
        if len(changes) != len(translations):
            raise ValueError('有译文无法定位到 LDT 字段，请重新导入原件')
        output, _ = replace_text(source, iter(changes))
        verify_ldt_rewrite(source, output, {(cell.row, cell.column): value for cell, value in changes})
        return table, output


READERS = {'latale-ldt': Latale()}
