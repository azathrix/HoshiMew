"""Discover SPF archives, loose LDT tables and interface textures."""

import json
import os
import sys
from pathlib import Path, PurePosixPath

from ..resources import Leaf, safe_path
from . import apply as apply, legacy as legacy
from .formats import (
    DEFAULT_CONFIG,
    NUMBERS,
    TOKENS,
    file_digest,
    read_config,
    replace_text,
    text_cells,
    verify_ldt_rewrite,
)
from .game_preview import ARCHIVE, applied_fingerprints
from .spf import Archive
from .workspace import STARTER_TERMS as STARTER_TERMS, validate_resource_translation

GAME = 'latale'
TITLE = '彩虹岛'
LANGUAGE = 'ko'
CONFIG = read_config(DEFAULT_CONFIG)


def delivery():
    from .package import LataleDelivery

    return LataleDelivery()


def picture_path(name):
    path = '/' + name.lower()
    return path.endswith('.png') and any(folder in path for folder in ('/interface/', '/ui/', '/loggin/'))


def matches(root, relative, file):
    return relative.lower().endswith(('.spf', '.ldt')) or picture_path(relative)


def native_tool(name):
    if getattr(sys, 'frozen', False):
        tool = Path(sys._MEIPASS) / 'spf-tools' / name
    else:
        data = Path(__file__).resolve().parent / 'data'
        tool = (data / 'tools' if name.startswith('cvoice') else data / 'releases/359.1326') / name
    if tool.is_file():
        return tool
    external = os.environ.get('GAME_TRANSLATOR_SPF_TOOLS')
    if external and Path(external).is_absolute() and (Path(external) / name).is_file():
        return Path(external) / name
    raise ValueError(
        f'彩虹岛 SPF 操作需要 {name}。请将 GAME_TRANSLATOR_SPF_TOOLS 设为可信工具目录的绝对路径并重启，'
        '或改用已解包的 LDT 和图片目录。'
    )


def source_file(relative, installed):
    """Keep the logical CVOICE name while reading the pre-overlay game bytes."""
    if relative.casefold() != ARCHIVE.casefold():
        return installed
    folder = installed.parent / '.latale-workbench-cvoice'
    marker = folder / 'transaction.json'
    if not marker.exists():
        return installed
    try:
        state = json.loads(marker.read_text(encoding='utf-8'))
        original_hash = state['originalSha256']
        applied = applied_fingerprints(state)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError('无法核对旧工作台的 CVOICE.SPF 应用记录，请检查 ' + str(marker)) from exc
    current = file_digest(installed)
    if current == original_hash:
        return installed
    if current not in applied:
        raise ValueError('当前 CVOICE.SPF 与旧工作台的应用记录不一致，请核对游戏版本和原版备份')
    backup = folder / 'original.spf'
    if not backup.is_file() or file_digest(backup) != original_hash:
        raise ValueError('当前 CVOICE.SPF 已应用汉化，找不到与应用记录匹配的原版备份：' + str(backup))
    return backup


def ldt_cells(data, path):
    fields = CONFIG.get(PurePosixPath(path).stem.upper())
    for cell in text_cells(data, fields):
        yield f'{cell.row_id}/{cell.field}', cell


class Table:
    kind = 'text'

    def entries(self, leaf):
        for key, cell in ldt_cells(leaf.data, leaf.path):
            yield key, cell.text, ''

    def write_table(self, path, data, values):
        changes = [(cell, values[k]) for k, cell in ldt_cells(data, path) if k in values]
        if len(changes) != len(values):
            raise ValueError(f'LDT 字段无法唯一回写：{path}')
        result, _ = replace_text(data, iter(changes))
        verify_ldt_rewrite(data, result, {(cell.row, cell.column): text for cell, text in changes})
        return result

    def protected(self, source):
        return TOKENS.findall(source) + NUMBERS.findall(source)

    def validate(self, source, value):
        validate_resource_translation(source, value, True, False)

    def memory_key(self, slot):
        return slot.partition('/')[2]

    memory_filter = "substr(slot,instr(slot,'/')+1)=?"


READERS = {'ldt': Table()}


def spf_leaves(path, relative, scratch, custom_reader):
    archive = Archive(path)
    with path.open('rb') as stream:
        for name, _, offset, length, _ in archive.members():
            reader = custom_reader('latale', name)
            if not reader:
                if name.endswith('.LDT') and PurePosixPath(name).stem in CONFIG:
                    reader = 'ldt'
                elif picture_path(name):
                    reader = 'png'
                else:
                    continue
            yield Leaf(reader, relative.upper(), safe_path(name), archive.read(stream, offset, length))


def leaves(path, relative, scratch, custom_reader):
    ext = path.suffix.lower()
    if ext == '.spf':
        yield from spf_leaves(path, relative, scratch, custom_reader)
    elif ext in {'.ldt', '.png'}:
        yield Leaf(ext[1:], '散装资源', safe_path(relative), path.read_bytes())
