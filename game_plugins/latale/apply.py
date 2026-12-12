from universal_translator.project_apply import child

from .game_preview import apply_preview, recover_preview


def validate_target(root):
    if not (root / 'LaTaleClient.exe').is_file() or not (root / 'CVOICE.SPF').is_file():
        raise ValueError('彩虹岛目录需要包含 LaTaleClient.exe 和 CVOICE.SPF')


def recovery_info(root):
    marker = child(root, '.latale-workbench-cvoice/transaction.json')
    return dict(
        available=marker.is_file(),
        summary='已找到 CVOICE.SPF 的应用记录，执行时将核验原版备份'
        if marker.is_file()
        else '此目录没有 CVOICE.SPF 的应用记录',
    )


def deploy(root, delivery=None):
    if delivery:
        if not (delivery / 'validation.json').is_file() or {f.name for f in delivery.iterdir()} != {
            'validation.json',
            'CVOICE.SPF',
        }:
            raise ValueError('自动应用需要完整游戏指纹和单个 CVOICE.SPF 覆盖包；散装资源请打开构建目录安装')
        return apply_preview(root, delivery)
    return '已还原原版 CVOICE.SPF' if recover_preview(root) else '当前游戏目录没有需要还原的覆盖包'
