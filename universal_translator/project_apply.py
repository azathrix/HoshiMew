"""Install a verified delivery and preserve the original files for recovery."""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from game_plugins.resources import file_digest

FOLDER = '.translator-localization'


def child(root, name):
    from .project_formats import safe_path

    path = root / safe_path(name)
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError('路径经过链接或已离开目标目录：' + name)
    return path


def digest(path):
    return file_digest(path) if path.is_file() else None


def read_state(root):
    marker = child(root, FOLDER + '/state.json')
    return json.loads(marker.read_text('utf8')) if marker.exists() else {}


@contextmanager
def lock_target(root):
    import msvcrt

    folder = child(root, FOLDER)
    folder.mkdir(exist_ok=True)
    with child(folder, 'lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError('另一工程正在应用或还原此实例') from None
        try:
            yield folder
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def place(dest, source, expected):
    if expected is None:
        dest.unlink(missing_ok=True)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        shutil.copyfile(source, tmp)
        if digest(tmp) != expected:
            raise ValueError('写入前校验失败：' + str(dest))
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def handler(p):
    from .project_formats import ADAPTERS

    plugin = ADAPTERS.get(p.settings()['game'])
    if not plugin or not hasattr(plugin, 'apply'):
        raise ValueError('此游戏读写器仅支持导出构建产物')
    return plugin.apply


def target(p, value):
    if not value:
        raise ValueError('请选择游戏安装目录或 Minecraft 实例目录')
    root = Path(value).resolve(strict=True)
    if not root.is_dir() or root == p.root or root.is_relative_to(p.root):
        raise ValueError('请选择工程以外的游戏目录')
    handler(p).validate_target(root)
    return root


def recovery_info(p, value):
    return handler(p).recovery_info(target(p, value))


def deploy(p, value, delivery=None):
    return handler(p).deploy(target(p, value), delivery)
