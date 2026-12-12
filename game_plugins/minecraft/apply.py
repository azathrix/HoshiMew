import json

from game_plugins.resources import write_json
from universal_translator import project_apply as storage
from universal_translator.project_apply import FOLDER, child, digest, lock_target, read_state


def validate_target(root):
    if not any((root / d).is_dir() for d in ('mods', 'resourcepacks', 'config/ftbquests')):
        raise ValueError('请选择包含 mods、resourcepacks 或 FTB 配置的 Minecraft 实例目录')


def recovery_info(root):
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


def allowed(name):
    parts = name.lower().split('/')
    return name == 'resourcepacks/localization-zh_cn.zip' or (
        parts[:3] == ['config', 'ftbquests', 'quests'] and name.lower().endswith('.snbt')
    )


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


def deploy(root, delivery=None):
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
                storage.place(backup, dest, before)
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
                    storage.place(dest, src, record['after'])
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
