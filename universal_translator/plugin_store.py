"""Official game adapters. Executable code is accepted only from the pinned catalog."""

import base64
import hashlib
import importlib
import importlib.util
import io
import json
import re
import os
import sys
import threading
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZipFile, ZIP_STORED

from . import project_formats as formats

BASE = 'https://raw.githubusercontent.com/azathrix/HoshiMew/main/registry/'
CATALOG = Path(__file__).resolve().parents[1] / 'registry' / 'catalog.json'
MAX_BYTES = 4 * 1024 * 1024
API = 1


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(name, limit):
    request = Request(
        BASE + name, headers={'User-Agent': 'HoshiMew-PluginStore/1', 'Cache-Control': 'no-cache'}
    )
    try:
        with build_opener(Direct).open(request, timeout=15) as response:
            data = response.read(limit + 1)
    except HTTPError as exc:
        raise ValueError(f'GitHub 返回 HTTP {exc.code}，请稍后刷新或从本地安装 ZIP') from None
    except (OSError, HTTPException):
        raise ValueError('无法连接 GitHub，请检查网络或从本地安装 ZIP') from None
    if len(data) > limit:
        raise ValueError('插件下载内容超出限制')
    return data


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', value):
        raise ValueError('插件版本号无效')
    return tuple(map(int, value.split('.')))


def validate(item):
    if not isinstance(item, dict) or not all(
        isinstance(item.get(k), str) for k in ('id', 'name', 'sha256', 'description')
    ):
        raise ValueError('插件信息缺失')
    version(item.get('version'))
    if not (
        re.fullmatch('[a-z][a-z0-9_]{1,39}', item['id'])
        and re.fullmatch('[0-9a-f]{64}', item['sha256'])
        and type(item.get('api')) is int
        and type(item.get('size')) is int
        and 0 < item['size'] <= MAX_BYTES
        and isinstance(item.get('formats'), list)
        and all(isinstance(f, str) for f in item['formats'])
    ):
        raise ValueError('插件清单无效')
    return item


def parse_catalog(raw):
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get('schema') != 1 or not isinstance(doc.get('plugins'), list):
        raise ValueError('无法识别此插件仓库版本')
    result = {}
    for item in doc['plugins']:
        key = validate(item)['id']
        if key in result:
            raise ValueError('插件 ID 重复')
        result[key] = item
    return result


def unpack(item, raw, folder):
    if item['api'] != API:
        raise ValueError('插件接口不兼容，请更新编辑器')
    if len(raw) != item['size'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
        raise ValueError('插件 SHA-256 校验失败，请刷新仓库后重试')
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if len(names) > 80 or len(set(n.casefold() for n in names)) != len(names):
                raise ValueError('插件存在重复文件或文件过多')
            if not {'__init__.py', 'adapter.py', 'plugin.json', 'LICENSE'} <= set(names):
                raise ValueError('插件缺少入口文件')
            for entry in archive.infolist():
                name = entry.filename
                if (
                    not re.fullmatch(r'LICENSE|[a-zA-Z_][a-zA-Z_0-9]{0,63}\.(?:py|json)', name)
                    or (hasattr(os.path, 'isreserved') and os.path.isreserved(name))
                    or entry.compress_type != ZIP_STORED
                    or entry.file_size > MAX_BYTES
                    or (entry.external_attr >> 28) != 8
                ):
                    raise ValueError('插件包含不支持的文件')
                content = archive.read(entry)
                if name.endswith('.py'):
                    compile(content, name, 'exec')
                (folder / name).write_bytes(content)
            data = json.loads((folder / 'plugin.json').read_bytes())
            if not isinstance(data, dict) or any(
                data.get(k) != item[k] for k in ('id', 'name', 'version', 'api')
            ):
                raise ValueError('插件身份或版本与仓库不一致')
            if set(data.get('files', [])) != set(names) - {'LICENSE', 'plugin.json'}:
                raise ValueError('插件文件与清单不一致')
    except (SyntaxError, BadZipFile, TypeError, RuntimeError) as exc:
        raise ValueError('无法读取插件包，请重新下载') from exc


def atomic(path, content):
    tmp = path.with_name(uuid4().hex + '.tmp')
    try:
        tmp.write_bytes(content)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class PluginStore:
    def __init__(self, root):
        self.root = root / 'game-plugins'
        self.root.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.catalog = parse_catalog(CATALOG.read_bytes())
        self.errors = []
        self.states = {}
        self.loaded = {}
        self.folders = []
        self.dev = set(formats.ADAPTERS) if formats.DEVELOPMENT else set()
        for path in sorted(self.root.glob('*.json')):
            try:
                state = json.loads(path.read_bytes())
                item = validate(state['current'])
                prev = state.get('previous')
                if path.stem != item['id'] or (prev and validate(prev)['id'] != path.stem):
                    raise ValueError('插件记录不匹配')
                if path.stem in self.dev:
                    continue
                self.states[path.stem] = state
                try:
                    self.activate(item)
                except Exception as exc:
                    if not prev:
                        raise
                    self.activate(prev)
                    self.save(prev, None)
                    self.errors.append(f'{item["name"]} 加载失败，已回退到 {prev["version"]}。{exc}')
            except Exception as exc:
                self.errors.append(f'{path.stem} 加载失败。{exc}')

    def package(self, item):
        return self.root / (item['sha256'] + '.zip')

    def save(self, item, previous):
        record = {'current': item, 'previous': previous}
        atomic(self.root / (item['id'] + '.json'), json.dumps(record, ensure_ascii=False).encode())
        self.states[item['id']] = record

    def activate(self, item):
        key = item['id']
        staging = TemporaryDirectory(prefix='hoshimew-plugin-')
        folder = Path(staging.name)
        name = 'game_plugins._installed_' + uuid4().hex
        try:
            unpack(item, self.package(item).read_bytes(), folder)
            spec = importlib.util.spec_from_file_location(name, folder / '__init__.py')
            package = importlib.util.module_from_spec(spec)
            sys.modules[name] = package
            spec.loader.exec_module(package)
            adapter = importlib.import_module(name + '.adapter')
            if adapter.GAME != key:
                raise ValueError('游戏 ID 与安装包不符')
            adapter.delivery()
            formats.register_adapter(adapter)
        except BaseException:
            for module in list(sys.modules):
                if module == name or module.startswith(name + '.'):
                    sys.modules.pop(module, None)
            staging.cleanup()
            raise
        self.folders.append(staging)
        self.loaded[key] = item

    def view(self):
        items = []
        for key in dict.fromkeys([*self.catalog, *self.states, *self.loaded]):
            record = self.states.get(key, {})
            current = record.get('current')
            active = self.loaded.get(key)
            item = self.catalog.get(key) or current or active
            dev = key in self.dev
            pending = bool(active and (not current or current['sha256'] != active['sha256']))
            items.append(
                {
                    **item,
                    'dev': dev,
                    'pending': pending,
                    'compatible': item['api'] == API,
                    'installed': item['version'] if dev else current and current['version'],
                    'active': dev or bool(active),
                    'rollback': (record.get('previous') or {}).get('version'),
                    'upgrade': bool(current and version(item['version']) > version(current['version'])),
                }
            )
        return {'items': items, 'errors': self.errors, 'profiles': formats.PROFILES.copy()}

    def dispatch(self, action, data):
        if action == 'plugin-refresh':
            remote = parse_catalog(download('catalog.json', 256 * 1024))
            with self.lock:
                for key, item in remote.items():
                    original = self.catalog.get(key)
                    if original and version(item['version']) <= version(original['version']):
                        if item['version'] == original['version'] and item['sha256'] != original['sha256']:
                            raise ValueError('同一版本内容有变，请等待仓库发布新版本')
                        continue
                    self.catalog[key] = item
                return self.view()
        with self.lock:
            if action == 'plugin-list':
                return self.view()
            if action == 'plugin-import':
                try:
                    raw = base64.b64decode(data['archive'], validate=True)
                except (ValueError, KeyError, TypeError):
                    raise ValueError('无法读取 ZIP 文件') from None
                digest = hashlib.sha256(raw).hexdigest()
                item = next((v for v in self.catalog.values() if v['sha256'] == digest), None)
                if not item:
                    raise ValueError('安装包未通过官方清单校验，请刷新仓库或选择对应版本')
                key = item['id']
            else:
                key = data.get('id')
                item = self.catalog.get(key)
            current = self.states.get(key, {}).get('current')
            if key in self.dev or not (current or item):
                raise ValueError('此插件不支持该操作')
            if action == 'plugin-remove':
                if not current:
                    raise ValueError('插件未安装')
                (self.root / (key + '.json')).unlink()
                record = self.states.pop(key)
                for old in (current, record.get('previous')):
                    if old:
                        self.package(old).unlink(missing_ok=True)
                return self.view()
            if action == 'plugin-rollback':
                previous = self.states.get(key, {}).get('previous')
                if not previous:
                    raise ValueError('没有可回退的版本')
                self.save(previous, current)
                return self.view()
            if not item or action not in ('plugin-install', 'plugin-import'):
                raise ValueError('未知的插件操作')
            if action == 'plugin-install' and data.get('sha256') != item['sha256']:
                raise ValueError('仓库已变化，请重新确认版本')
            if current and version(item['version']) <= version(current['version']):
                if item['sha256'] != current['sha256']:
                    raise ValueError('拒绝用旧包或同版本不同内容覆盖已安装的插件')
            if action == 'plugin-install':
                raw = download(key + '.zip', item['size'])
            return self.install(item, raw)

    def install(self, item, raw):
        with TemporaryDirectory() as tmp:
            unpack(item, raw, Path(tmp))
        key = item['id']
        record = self.states.get(key, {})
        old = record.get('current')
        previous = record.get('previous')
        atomic(self.package(item), raw)
        if not old or old['sha256'] != item['sha256']:
            self.save(item, old)
        if key not in self.loaded:
            try:
                self.activate(item)
            except Exception as exc:
                if old:
                    self.save(old, previous)
                else:
                    (self.root / (key + '.json')).unlink(missing_ok=True)
                    self.states.pop(key, None)
                raise ValueError(f'插件无法启用，已撤销安装。{exc}') from exc
        if previous and old and old['sha256'] != item['sha256'] and previous['sha256'] != item['sha256']:
            self.package(previous).unlink(missing_ok=True)
        return self.view()
