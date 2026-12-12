"""Install a verified delivery and preserve the original files for recovery."""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from latale_workbench.formats import file_digest
from latale_workbench.game_preview import apply_preview, recover_preview
from latale_workbench.workspace import write_json

FOLDER = '.translator-localization'


def child(root, name):
    from .project_formats import safe_path

    path = root / safe_path(name)
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError('路径经过链接或已离开目标目录：' + name)
    return path


def allowed(name):
    parts = name.lower().split('/')
    return name == 'resourcepacks/localization-zh_cn.zip' or (
        parts[:3] == ['config', 'ftbquests', 'quests'] and name.lower().endswith('.snbt')
    )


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


def baseline(root, name, installed):
    # A localized FTB file may itself be a scan input on the next run.
    if not allowed(name):
        return installed
    state = read_state(root).get(name)
    if not state:
        return installed
    if digest(installed) not in (state['after'], state.get('previous', state['after'])):
        raise ValueError('应用后文件已被外部修改：' + name)
    original = child(root, FOLDER + '/originals/' + name)
    if digest(original) != state['before']:
        raise ValueError('原件备份校验失败：' + name)
    return original


def minecraft(root, delivery=None):
    if delivery is None and not (root / FOLDER / 'state.json').exists():
        return '当前实例没有需要还原的文件'
    with lock_target(root) as folder:
        prior = read_state(root)
        files = json.loads((delivery / 'delivery.json').read_text('utf8')) if delivery else {}
        if delivery and not files:
            raise ValueError('构建没有可应用的资源')
        if not prior and not files:
            return '当前实例没有需要还原的文件'
        plan = {}
        for name in sorted(prior.keys() | files.keys()):
            if not allowed(name):
                raise ValueError('该资源请从构建目录手动安装：' + name)
            dest = child(root, name)
            current = digest(dest)
            old = prior.get(name)
            before = old['before'] if old else current
            backup = child(folder, 'originals/' + name)
            if old:
                if current not in {old['after'], old.get('previous', old['after'])}:
                    raise ValueError('文件已在编辑器外更改，已保留：' + name)
                if digest(backup) != before:
                    raise ValueError('原件备份校验失败：' + name)
            elif before:
                place(backup, dest, before)
            else:
                backup.unlink(missing_ok=True)
            entry = files.get(name)
            if entry:
                if 'original' in entry and before != entry['original']:
                    raise ValueError('实例版本与构建来源不匹配：' + name)
                if digest(child(delivery, name)) != entry['sha256']:
                    raise ValueError('构建产物校验失败：' + name)
            plan[name] = dict(before=before, previous=current, after=entry['sha256'] if entry else before)
        marker = folder / 'state.json'
        write_json(marker, plan)
        try:
            for name, record in plan.items():
                dest = child(root, name)
                if digest(dest) != record['previous']:
                    raise ValueError('写入期间文件已更改：' + name)
                if record['previous'] != record['after']:
                    src = child(delivery, name) if name in files else child(folder, 'originals/' + name)
                    place(dest, src, record['after'])
        except (ValueError, OSError) as exc:
            raise ValueError(f'应用事务中断，可重试或还原原件。{exc}') from exc
        write_json(
            marker, {n: {'before': r['before'], 'after': r['after']} for n, r in plan.items() if n in files}
        )
    if not delivery:
        return '已还原实例中的原件并移除本次新增的文件'
    result = f'已应用 {len(files)} 个文件'
    if 'resourcepacks/localization-zh_cn.zip' in files:
        result += ' · 请在游戏资源包设置中启用 localization-zh_cn'
    return result


def target(p, value):
    if not value:
        raise ValueError('请选择游戏安装目录或 Minecraft 实例目录')
    root = Path(value).resolve(strict=True)
    if not root.is_dir() or root == p.root or root.is_relative_to(p.root):
        raise ValueError('请选择工程以外的游戏目录')
    game = p.settings()['game']
    if game == 'latale':
        if not (root / 'LaTaleClient.exe').is_file() or not (root / 'CVOICE.SPF').is_file():
            raise ValueError('彩虹岛目录需要包含 LaTaleClient.exe 和 CVOICE.SPF')
    elif game == 'minecraft':
        if not any((root / d).is_dir() for d in ('mods', 'resourcepacks', 'config/ftbquests')):
            raise ValueError('请选择包含 mods、resourcepacks 或 FTB 配置的 Minecraft 实例目录')
    else:
        raise ValueError('此游戏读写器仅支持导出构建产物')
    return root


def recovery_info(p, value):
    root = target(p, value)
    if p.settings()['game'] == 'minecraft':
        state = read_state(root)
        restore = sum(row['before'] is not None for row in state.values())
        return dict(
            available=bool(state),
            summary=(
                f'还原 {restore} 个被替换的文件，移除 {len(state) - restore} 个由工具新增的文件'
                if state
                else '此实例没有待还原的应用记录'
            ),
        )
    marker = child(root, '.latale-workbench-cvoice/transaction.json')
    return dict(
        available=marker.is_file(),
        summary='已找到 CVOICE.SPF 的应用记录，执行时将核验原版备份'
        if marker.is_file()
        else '此目录没有 CVOICE.SPF 的应用记录',
    )


def deploy(p, value, delivery=None):
    root = target(p, value)
    if p.settings()['game'] == 'minecraft':
        return minecraft(root, delivery)
    if delivery:
        if not (delivery / 'validation.json').is_file() or {f.name for f in delivery.iterdir()} != {
            'validation.json',
            'CVOICE.SPF',
        }:
            raise ValueError('自动应用需要完整游戏指纹和单个 CVOICE.SPF 覆盖包；散装资源请打开构建目录安装')
        return apply_preview(root, delivery)
    return '已还原原版 CVOICE.SPF' if recover_preview(root) else '当前游戏目录没有需要还原的覆盖包'
