"""Game profiles select an adapter. External readers take precedence over built-ins."""

import os
import re
from pathlib import Path

import importlib
import sys

from game_plugins.resources import PRINTF, Leaf, digest, safe_path

from . import project_apply
from .plugins import PLUGINS


def __getattr__(name):
    # Keep the original public helpers for developer readers.
    if name in {'Language', 'quest_language', 'LANG', 'client_pack_format', 'prefer_current_mods'}:
        if 'minecraft' in ADAPTERS:
            return getattr(ADAPTERS['minecraft'], name)
    if name == 'native_tool' and 'latale' in ADAPTERS:
        return ADAPTERS['latale'].native_tool
    raise AttributeError(name)


SCAN_VERSION = '2.1'
MARKS = re.compile(PRINTF + r'|§[a-fk-or0-9]|&[a-fk-or0-9](?!\w)|\{[a-zA-Z0-9_.:-]+\}|\n', re.I)


class Picture:
    kind = 'image'

    def entries(self, leaf):
        yield 'image', digest(leaf.data), ''


class ImageText:
    # Derived entries have no standalone game file. Their PNG owns serialization.
    kind = 'text'


READERS = {'image-text': ImageText(), 'png': Picture()}
PROFILES = {}
ADAPTERS = {}


def register_game(key, title, language):
    if (
        key in PROFILES
        or not re.fullmatch(r'[a-z][a-z0-9_-]+', key)
        or not title.strip()
        or not language.strip()
    ):
        raise ValueError('游戏类型注册无效')
    PROFILES[key] = {'title': title, 'language': language}


def register_adapter(adapter):
    legacy = getattr(getattr(adapter, 'legacy', None), 'READERS', {})
    if READERS.keys() & adapter.READERS.keys() or PLUGINS.keys() & legacy.keys():
        raise ValueError('插件读写器 ID 重复')
    if not all(callable(getattr(adapter, k, None)) for k in ('delivery', 'source_file', 'matches', 'leaves')):
        raise ValueError('插件缺少资源发现或构建入口')
    for reader in adapter.READERS.values():
        if reader.kind not in ('text', 'image') or not callable(getattr(reader, 'entries', None)):
            raise ValueError('无效的插件读写器')
    register_game(adapter.GAME, adapter.TITLE, adapter.LANGUAGE)
    ADAPTERS[adapter.GAME] = adapter
    READERS.update(adapter.READERS)
    PLUGINS.update(legacy)


DEVELOPMENT = not getattr(sys, 'frozen', False) and os.environ.get('HOSHIMEW_PACKAGED_PLUGINS') != '1'
if DEVELOPMENT:
    for key in ('minecraft', 'latale'):
        register_adapter(importlib.import_module('game_plugins.' + key + '.adapter'))


EXTENSIONS = {}


def register_reader(key, instance, games, matches):
    if key in READERS or instance.kind not in {'text', 'image'}:
        raise ValueError('重复的读写器 ID 或无效的条目类型')
    READERS[key] = instance
    EXTENSIONS[key] = (set(games), matches)


def custom_reader(game, path):
    for key, (games, matches) in EXTENSIONS.items():
        if game in games and matches(path):
            return key


def protected(reader, source):
    if reader in READERS and hasattr(READERS[reader], 'protected'):
        return READERS[reader].protected(source)
    return MARKS.findall(source)


def validate(reader, source, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('译文不能为空')
    if reader in READERS and hasattr(READERS[reader], 'validate'):
        READERS[reader].validate(source, value)
    elif protected(reader, source) != protected(reader, value):
        raise ValueError('译文中的占位符、颜色标记或换行与原文不一致')


def validate_ai(reader, source, value, language):
    validate(reader, source, value)
    if language == 'ko' and re.search('[가-힣]', source) and re.search('[가-힣]{2,}', value):
        raise ValueError('译文仍含韩文，请翻译遗漏的词语并保留格式标记')


def source_file(game, relative, installed):
    adapter = ADAPTERS.get(game)
    return adapter.source_file(relative, installed) if adapter else installed


def profile_files(root, game, project=None):
    if root.is_file():
        yield root.name, root
        return

    def inaccessible(error):
        raise error

    for directory, folders, files in os.walk(root, onerror=inaccessible):
        folders[:] = sorted(
            d
            for d in folders
            if d.lower()
            not in {
                'saves',
                project_apply.FOLDER,
                'logs',
                'screenshots',
                'libraries',
                'versions',
                'backups',
                'backup',
                '.git',
                '.latale-workbench-cvoice',
            }
            and Path(directory) / d != project
            and not (Path(directory) / d).is_symlink()
        )
        for name in sorted(files):
            file = Path(directory) / name
            if file.is_symlink():
                continue
            relative = file.relative_to(root).as_posix()
            adapter = ADAPTERS.get(game)
            if (adapter and adapter.matches(root, relative, file)) or custom_reader(game, relative):
                yield relative, file


def leaves(path, relative, game, scratch):
    extra = custom_reader(game, relative)
    if extra:
        yield Leaf(extra, '散装资源', safe_path(relative), path.read_bytes())
    elif game in ADAPTERS:
        yield from ADAPTERS[game].leaves(path, relative, scratch, custom_reader)
