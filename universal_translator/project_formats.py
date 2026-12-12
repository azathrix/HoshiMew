"""Game profiles discover containers; leaf readers only see logical paths and bytes."""

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from latale_workbench.formats import (
    DEFAULT_CONFIG,
    NUMBERS,
    PRINTF,
    SPF_ENTRY,
    TOKENS,
    file_digest,
    read_config,
    replace_text,
    text_cells,
    verify_ldt_rewrite,
)
from latale_workbench.game_preview import ARCHIVE, applied_fingerprints, spf_header
from latale_workbench.preview_build import tool_call
from latale_workbench.workspace import validate_resource_translation
from . import quest_text, project_apply

SCAN_VERSION = '2.1'
CONFIG = read_config(DEFAULT_CONFIG)
MARKS = re.compile(PRINTF + r'|§[a-fk-or0-9]|&[a-fk-or0-9](?!\w)|\{[a-zA-Z0-9_.:-]+\}|\n', re.I)
QUEST_MARKS = re.compile(PRINTF + r'|§[a-fk-or0-9]|&[a-fk-or0-9]|\{[^{}\n]+\}|\\+n|\r\n?|\n', re.I)
LANG = re.compile(r'assets/([a-z0-9_.-]+)/lang/en_us\.json$')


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


def native_tool(name):
    if getattr(sys, 'frozen', False):
        tool = Path(sys._MEIPASS) / 'spf-tools' / name
    else:
        data = Path(__file__).resolve().parents[1] / 'latale_workbench/data'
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


def source_file(game, relative, installed):
    """Keep the logical CVOICE name while reading the pre-overlay game bytes."""
    if game == 'minecraft' and project_apply.allowed(relative):
        root = installed.parents[len(PurePosixPath(relative).parts) - 1]
        return project_apply.baseline(root, relative, installed)
    if game != 'latale' or relative.casefold() != ARCHIVE.casefold():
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


@dataclass
class Leaf:
    reader: str
    group: str
    path: str
    data: bytes
    existing: bytes = b''


def client_pack_format(path):
    from zipfile import BadZipFile

    if not path.is_dir():
        return None
    for jar in sorted(path.glob('*.jar')):
        try:
            with ZipFile(jar) as archive:
                if 'version.json' not in archive.namelist() or archive.getinfo('version.json').file_size > 65536:
                    continue
                version = json.loads(archive.read('version.json'))
                value = version.get('pack_version', {}).get('resource')
                if type(value) is int and 1 <= value <= 999:
                    return str(value)
        except (BadZipFile, AttributeError, ValueError, KeyError):
            continue
    return None


def strings(data):
    # Some shipped language files have literal tabs inside quoted strings.
    values = json.loads(data.decode('utf-8-sig'), strict=False)
    if not isinstance(values, dict):
        raise ValueError('语言文件需要由键值表组成')
    return values


def fragments(value, path=()):
    if isinstance(value, str):
        if value.strip() and any(c.isalpha() for c in value):
            yield path, value
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from fragments(child, (*path, i))
    elif isinstance(value, dict):
        for key in ('text', 'extra', 'with'):
            if key in value:
                yield from fragments(value[key], (*path, key))


def fragment_key(key, path):
    return '@component/' + json.dumps([key, *path], ensure_ascii=False, separators=(',', ':'))


class Language:
    kind = 'text'

    def entries(self, leaf):
        chinese = strings(leaf.existing) if leaf.existing else {}
        source = strings(leaf.data)
        for key, value in source.items():
            existing = chinese.get(key, '')
            if isinstance(value, str):
                if value.strip():
                    yield key, value, existing if isinstance(existing,str) else ''.join(v for _,v in fragments(existing))
                continue
            translated = dict(fragments(existing))
            for path, text in fragments(value):
                slot = fragment_key(key, path)
                if slot in source:
                    raise ValueError('富文本路径与普通语言键重复')
                yield slot, text, translated.get(path, existing if isinstance(existing,str) else '')

    def localized(self, data, existing, values):
        if not any(key.startswith('@component/') for key in values):
            return values
        source = strings(data)
        zh = strings(existing) if existing else {}
        out = {k:v for k,v in values.items() if k in source and isinstance(source[k],str)}
        consumed = set(out)
        for key, value in source.items():
            if isinstance(value,str):
                continue
            prior = dict(fragments(zh.get(key)))
            for path, text in fragments(value):
                slot = fragment_key(key,path)
                if slot in values:
                    consumed.add(slot)
                    out[key] = value
                    target = text[:len(text)-len(text.lstrip())] + values[slot].strip() + text[len(text.rstrip()):]
                elif path in prior:
                    target = prior[path]
                else:
                    continue
                parent=value
                for part in path[:-1]:
                    parent=parent[part]
                parent[path[-1]]=target
        if consumed!=values.keys():
            raise ValueError('富文本位置已经变化，请重新扫描')
        return out

    def write(self, data, values):
        return (json.dumps(values, ensure_ascii=False, indent=2) + '\n').encode()


class Quest:
    kind = 'text'

    def entries(self, leaf):
        for key, text, _, _ in quest_text.locate(leaf.data.decode('utf-8-sig')):
            yield key, text, ''

    def write(self, data, values):
        text = data.decode('utf-8-sig')
        positions = list(quest_text.locate(text))
        for key, _, start, end in reversed(positions):
            if key in values:
                text = text[:start] + json.dumps(values[key], ensure_ascii=False) + text[end:]
        output = text.encode('utf-8-sig' if data.startswith(b'\xef\xbb\xbf') else 'utf-8')
        checked = {k: v for k, v, _, _ in quest_text.locate(text)}
        if any(checked.get(k) != v for k, v in values.items()):
            raise ValueError('FTB 任务回读不一致')
        return output


def quest_language(data):
    tree = quest_text.parse_tree(data.decode('utf-8-sig'))
    if not isinstance(tree, dict):
        raise ValueError('FTB 语言文件需要包含键值表')
    result = {}
    for key, value in tree.items():
        items = value if isinstance(value, list) else [value]
        if any(not isinstance(t, tuple) or t[0] not in {'string', 'word'} for t in items):
            raise ValueError(f'不支持的 FTB 语言字段：{key}')
        values = [quest_text.string_value(t) for t in items]
        result[key] = values if isinstance(value, list) else values[0]
    return result


class QuestLanguage:
    kind = 'text'

    def entries(self, leaf):
        zh = quest_language(leaf.existing) if leaf.existing else {}
        for key, v in quest_language(leaf.data).items():
            for i, text in enumerate(v if isinstance(v, list) else [v]):
                target = zh.get(key, '')
                if isinstance(target, list):
                    target = target[i] if i < len(target) else ''
                if text.strip() and QUEST_MARKS.sub('',text).strip():
                    yield f'{key}/{i}', text, target

    def localized(self, source, existing, values):
        en = quest_language(source)
        out = quest_language(existing) if existing else {}
        for key, item in en.items():
            parts = item if isinstance(item, list) else [item]
            if not any(f'{key}/{i}' in values for i in range(len(parts))):
                continue
            baseline = out.get(key, item)
            base = baseline if isinstance(baseline, list) else [baseline]
            target = [
                values.get(f'{key}/{i}', base[i] if i < len(base) else text) for i, text in enumerate(parts)
            ]
            out[key] = target if isinstance(item, list) else target[0]
        raw = json.dumps(out, ensure_ascii=False, indent=2).encode()
        if quest_language(raw) != out:
            raise ValueError('FTB 语言文件回读不一致')
        return raw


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


class Picture:
    kind = 'image'

    def entries(self, leaf):
        yield 'image', digest(leaf.data), ''


class ImageText:
    # Derived entries have no standalone game file. Their PNG owns serialization.
    kind = 'text'


READERS = {
    'image-text': ImageText(),
    'lang': Language(),
    'ftb': Quest(),
    'ftb-lang': QuestLanguage(),
    'ldt': Table(),
    'png': Picture(),
}


# Developer extensions match logical paths both in folders and inside containers.
# Entries are (stable slot, original string, existing translation).
PROFILES = {
    'minecraft': {'title': 'Minecraft 整合包', 'language': 'en'},
    'latale': {'title': '彩虹岛', 'language': 'ko'},
}


def register_game(key, title, language):
    if (
        key in PROFILES
        or not re.fullmatch(r'[a-z][a-z0-9_-]+', key)
        or not title.strip()
        or not language.strip()
    ):
        raise ValueError('游戏类型注册无效')
    PROFILES[key] = {'title': title, 'language': language}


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
    if reader in EXTENSIONS and hasattr(READERS[reader], 'protected'):
        return READERS[reader].protected(source)
    if reader == 'ldt':
        return TOKENS.findall(source) + NUMBERS.findall(source)
    return (QUEST_MARKS if reader in ('ftb', 'ftb-lang') else MARKS).findall(source)


def validate(reader, source, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('译文不能为空')
    if reader in EXTENSIONS and hasattr(READERS[reader], 'validate'):
        READERS[reader].validate(source, value)
    elif reader == 'ldt':
        validate_resource_translation(source, value, True, False)
    elif protected(reader, source) != protected(reader, value):
        raise ValueError('译文中的占位符、颜色标记或换行与原文不一致')


def validate_ai(reader, source, value, language):
    validate(reader, source, value)
    if language == 'ko' and re.search('[가-힣]', source) and re.search('[가-힣]{2,}', value):
        raise ValueError('译文仍含韩文，请翻译遗漏的词语并保留格式标记')


def picture_path(name, game):
    path = '/' + name.lower()
    if not path.endswith('.png'):
        return False
    return (
        game == 'latale'
        and ('/interface/' in path or '/ui/' in path or '/loggin/' in path)
        or game == 'minecraft'
        and ('/textures/gui/' in path or '/textures/font/' in path)
    )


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
            low = '/' + relative.lower()
            if game == 'latale':
                match = low.endswith(('.spf', '.ldt')) or picture_path(relative, game)
            elif game == 'minecraft':
                match = (
                    (low.endswith('.jar') and ('/mods/' in low or file.parent == root))
                    or (low.endswith('.zip') and '/resourcepacks/' in low)
                    or (
                        '/ftbquests/quests/' in low
                        and low.endswith('.snbt')
                        and ('/lang/' not in low or '/lang/en_us/' in low or low.endswith('/lang/en_us.snbt'))
                    )
                    or '/assets/' in low
                    and (low.endswith('/lang/en_us.json') or picture_path(relative, game))
                )
            else:
                match = False
            if relative == 'resourcepacks/localization-zh_cn.zip' and game == 'minecraft':
                if not project_apply.baseline(root, relative, file).is_file():
                    continue
            if match or custom_reader(game, relative):
                yield relative, file


def prefer_current_mods(sources):
    """Only resolve co-installed releases with the same prefix, loader and numeric metadata."""
    candidates = {}
    for name, path in sources.items():
        if path.suffix.lower() == '.jar' and path.parent.name.lower() == 'mods':
            match = re.fullmatch(r'(.+?)[-_](\d+(?:\.\d+)+)', path.stem)
            if match:
                candidates.setdefault((path.parent, match[1]), []).append((name, match[2]))
    skipped = []
    for group in candidates.values():
        if len(group) < 2:
            continue
        releases = {}
        for name, version in group:
            with ZipFile(sources[name]) as archive:
                for manifest in ('META-INF/neoforge.mods.toml','META-INF/mods.toml'):
                    if manifest not in archive.namelist() or archive.getinfo(manifest).file_size>1_000_000:
                        continue
                    doc=archive.read(manifest).decode('utf-8-sig')
                    header=re.search(r'(?m)^\s*\[\[mods\]\]([^\[]+)',doc)
                    if not header or doc.count('[[mods]]')!=1:
                        continue
                    mod=re.search(r'(?m)^\s*modId\s*=\s*"([\w.-]+)"',header[1])
                    if mod and re.search(r'(?m)^\s*version\s*=\s*"'+re.escape(version)+'"',header[1]):
                        releases.setdefault((manifest,mod[1]),[]).append((tuple(map(int,version.split('.'))),name))
                    break
        for versions in releases.values():
            latest, chosen=max(versions)
            for version,name in versions:
                if version<latest:
                    sources.pop(name)
                    skipped.append(f'{name} → {chosen}')
    return skipped


def mc_archive(path):
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        if 'version.json' in names and 'assets/minecraft/lang/en_us.json' in names and 'net/minecraft/client/main/Main.class' in names:
            return
        group = re.sub(r'[-_+ ]v?\d.*$', '', path.stem, flags=re.I) or path.stem
        if 'fabric.mod.json' in names:
            group = json.loads(archive.read('fabric.mod.json')).get('id') or group
        elif 'META-INF/mods.toml' in names:
            found = re.search(
                r'^\s*modId\s*=\s*["\x27]([\w.-]+)', archive.read('META-INF/mods.toml').decode(), re.M
            )
            if found:
                group = found[1]

        def read(member):
            if archive.getinfo(member).file_size > 64 * 1024 * 1024:
                raise ValueError(f'资源过大：{member}')
            return archive.read(member)

        for name in sorted(names):
            extra = custom_reader('minecraft', name)
            if extra:
                yield Leaf(extra, group, safe_path(name), read(name))
            elif LANG.fullmatch(name):
                target = name.removesuffix('en_us.json') + 'zh_cn.json'
                yield Leaf('lang', group, name, read(name), read(target) if target in names else b'')
            elif name.startswith('assets/') and picture_path(name, 'minecraft'):
                yield Leaf('png', group, safe_path(name), read(name))


def spf_leaves(path, relative, scratch):
    header = spf_header(path)
    with TemporaryDirectory(dir=scratch) as tmp:
        plain = path
        if header.encrypted:
            plain = Path(tmp) / 'source.spf'
            tool_call(native_tool('latale-spf.exe'), 'decrypt', path, '--output', plain)
        with plain.open('rb') as stream:
            index = stream.seek(0, 2) - SPF_ENTRY.size * (header.entries + 1)
            stream.seek(index)
            rows = stream.read(header.entries * SPF_ENTRY.size)
            for raw, offset, length, _ in SPF_ENTRY.iter_unpack(rows):
                name = raw.partition(b'\0')[0].decode('cp949', errors='replace').replace('\\', '/').upper()
                extra = custom_reader('latale', name)
                if extra:
                    reader = extra
                elif name.endswith('.LDT') and PurePosixPath(name).stem in CONFIG:
                    reader = 'ldt'
                elif picture_path(name, 'latale'):
                    reader = 'png'
                else:
                    continue
                if offset + length > index:
                    raise ValueError(f'SPF 成员超出索引范围：{name}')
                stream.seek(offset)
                yield Leaf(reader, relative.upper(), safe_path(name), stream.read(length))


def leaves(path, relative, game, scratch):
    ext = path.suffix.lower()
    extra = custom_reader(game, relative)
    if extra:
        yield Leaf(extra, '散装资源', safe_path(relative), path.read_bytes())
    elif game == 'minecraft' and ext in {'.zip', '.jar'}:
        yield from mc_archive(path)
    elif game == 'latale' and ext == '.spf':
        yield from spf_leaves(path, relative, scratch)
    elif game == 'latale' and ext == '.ldt':
        yield Leaf('ldt', '散装资源', safe_path(relative), path.read_bytes())
    elif ext == '.snbt' and game == 'minecraft':
        logical = relative.removeprefix('overrides/')
        if '/lang/en_us' in relative:
            target = path.with_name('zh_cn.snbt')
            if '/lang/en_us/' in relative:
                parts = list(path.parts)
                locale_index = max(
                    i for i in range(1, len(parts)) if parts[i - 1 : i + 1] == ['lang', 'en_us']
                )
                parts[locale_index] = 'zh_cn'
                target = Path(*parts)
            logical_target = relative.replace('/lang/en_us', '/lang/zh_cn')
            target = source_file(game, logical_target, target)
            yield Leaf(
                'ftb-lang',
                'FTB Quests',
                safe_path(logical),
                path.read_bytes(),
                target.read_bytes() if target.is_file() else b'',
            )
        else:
            yield Leaf('ftb', 'FTB Quests', safe_path(logical), path.read_bytes())
    elif game == 'minecraft' and 'assets/' in relative and ext in {'.json', '.png'}:
        logical = relative[relative.index('assets/') :]
        if LANG.fullmatch(logical):
            other = path.with_name('zh_cn.json')
            yield Leaf(
                'lang',
                relative[: -len(logical)] or '资源目录',
                logical,
                path.read_bytes(),
                other.read_bytes() if other.is_file() else b'',
            )
        elif ext == '.png':
            yield Leaf('png', relative[: -len(logical)] or '资源目录', safe_path(logical), path.read_bytes())
    elif game == 'latale' and ext == '.png':
        yield Leaf('png', '散装资源', safe_path(relative), path.read_bytes())
