import json
import os
import shutil
import struct
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .formats import SPF_ENCRYPTED, SPF_ENTRY, file_digest
from .workspace import write_json


ARCHIVE = 'CVOICE.SPF'
CLIENT = 'LaTaleClient.exe'
PREVIEW_FOLDER = 'game-preview'
DEFAULT_GAME = Path(r'C:\NaverGame\LaTale')


@dataclass(frozen=True)
class SpfHeader:
    version: int
    encrypted: bool
    file_id: int
    entries: int


def spf_header(path: Path) -> SpfHeader:
    with path.open('rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        if size < SPF_ENTRY.size:
            raise ValueError(f'{path.name} 的 SPF 文件尾不完整')
        stream.seek(-SPF_ENTRY.size, os.SEEK_END)
        footer = stream.read(SPF_ENTRY.size)
    index_size, file_id = struct.unpack_from('<II', footer)
    version, = struct.unpack_from('<I', footer, SPF_ENTRY.size - 4)
    if not index_size or index_size % SPF_ENTRY.size or index_size > size - SPF_ENTRY.size:
        raise ValueError(f'{path.name} 的 SPF 索引范围无效')
    return SpfHeader(version & ~SPF_ENCRYPTED, bool(version & SPF_ENCRYPTED), file_id,
                     index_size // SPF_ENTRY.size)


def preview_location(workspace: Path) -> Path:
    folder = workspace.parent
    if folder.name.startswith('LaTale-verified-'):
        folder = folder.parent
    return folder / PREVIEW_FOLDER


def check_package(game: Path, package: Path, original_cvoice: Path | None = None) -> dict:
    manifest = package / 'validation.json'
    if not manifest.is_file():
        raise ValueError('当前工作区没有已验收的游戏测试包，请打开对应版本的工作库')
    data = json.loads(manifest.read_text(encoding='utf-8'))
    original = original_cvoice if original_cvoice is not None else game / ARCHIVE
    modified = package / ARCHIVE
    if not (game / ARCHIVE).is_file() or not (game / CLIENT).is_file():
        raise ValueError('请选择同时包含 CVOICE.SPF 和 LaTaleClient.exe 的游戏目录')
    if not original.is_file():
        raise ValueError(f'找不到原版 CVOICE.SPF 备份 {original}')
    original_header = spf_header(original)
    preview_header = spf_header(modified)
    if (asdict(original_header) != data['originalHeader'] or asdict(preview_header) != data['previewHeader']
            or original_header.file_id != 13 or preview_header.file_id != original_header.file_id
            or preview_header.version != original_header.version or preview_header.encrypted != original_header.encrypted):
        raise ValueError('原版与测试包的 SPF 版本、文件编号或加密状态不匹配')
    if file_digest(modified) != data['previewSha256']:
        raise ValueError('测试包校验失败，请重新生成 CVOICE.SPF')
    fingerprints = data['installedSha256']
    if set(fingerprints) != {ARCHIVE, 'ROWID.SPF', 'BARY.SPF'}:
        raise ValueError('测试包缺少对应版本的原版资源指纹')
    for filename, expected in fingerprints.items():
        path = original if filename == ARCHIVE else game / filename
        if not path.is_file() or file_digest(path) != expected:
            raise ValueError(f'游戏的 {filename} 与制作测试包时的原版不一致，请按当前版本重新打包')
    return data


@contextmanager
def transaction_directory(game: Path):
    import msvcrt

    folder = game / '.latale-workbench-cvoice'
    folder.mkdir(exist_ok=True)
    with (folder / 'lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError('另一个工作台正在操作 CVOICE.SPF') from error
        try:
            yield folder
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def restore_archive(game: Path, folder: Path) -> bool:
    marker = folder / 'transaction.json'
    if not marker.exists():
        return False
    state = json.loads(marker.read_text(encoding='utf-8'))
    destination = game / ARCHIVE
    backup = folder / 'original.spf'
    current = file_digest(destination) if destination.exists() else None
    if current != state['originalSha256']:
        if current is not None and current not in applied_fingerprints(state):
            raise ValueError(f'游戏包在测试期间发生变化，当前文件已保留，原版备份位于 {backup}')
        if not backup.is_file() or file_digest(backup) != state['originalSha256']:
            raise ValueError(f'原版备份无法通过校验，请检查 {backup}')
        try:
            os.replace(backup, destination)
        except PermissionError as error:
            raise ValueError(f'无法写入 CVOICE.SPF。请关闭游戏并确认目录可写，再点「还原原版」。备份位于 {backup}') from error
        if file_digest(destination) != state['originalSha256']:
            raise ValueError('还原后的 CVOICE.SPF 校验失败')
    backup.unlink(missing_ok=True)
    (folder / 'preview.spf').unlink(missing_ok=True)
    marker.unlink()
    return True


def recover_preview(game: Path) -> bool:
    if not game.is_dir():
        raise ValueError('请选择游戏安装目录')
    if not (game / '.latale-workbench-cvoice').is_dir():
        return False
    with transaction_directory(game) as folder:
        return restore_archive(game, folder)


def applied_fingerprints(state: dict) -> set[str]:
    return {value for key in ('previewSha256', 'previousPreviewSha256') if (value := state.get(key))}


def apply_preview(game: Path, package: Path) -> str:
    if os.name != 'nt' or not game.is_dir():
        raise ValueError('请选择 Windows 上的游戏安装目录')
    game = game.resolve()
    destination = game / ARCHIVE
    if not destination.is_file() or not (game / CLIENT).is_file():
        raise ValueError('请选择同时包含 CVOICE.SPF 和 LaTaleClient.exe 的游戏目录')
    with transaction_directory(game) as folder:
        marker = folder / 'transaction.json'
        backup = folder / 'original.spf'
        staged = folder / 'preview.spf'
        current = file_digest(destination)
        original = destination
        if marker.is_file():
            state = json.loads(marker.read_text(encoding='utf-8'))
            if current != state['originalSha256']:
                if current not in applied_fingerprints(state):
                    raise ValueError(f'CVOICE.SPF 已发生变化，游戏文件和原版备份已保留。备份位于 {backup}')
                original = backup
        data = check_package(game, package, original)
        before = data['installedSha256'][ARCHIVE]
        after = data['previewSha256']
        if current == after:
            return '当前所选翻译已经应用。'
        if original == destination:
            shutil.copy2(destination, backup)
        if file_digest(backup) != before:
            raise ValueError('原版 CVOICE.SPF 备份校验失败')

        try:
            shutil.copy2(package / ARCHIVE, staged)
            if file_digest(staged) != after or file_digest(destination) != current:
                raise ValueError('替换前文件校验失败，请重新检查游戏目录和翻译包')
            record = {'originalSha256': before, 'previewSha256': after}
            if current != before:
                # Both hashes are valid if the workbench stops before the atomic replacement.
                record['previousPreviewSha256'] = current
            write_json(marker, record)
            os.replace(staged, destination)
        except PermissionError as error:
            raise ValueError('无法写入 CVOICE.SPF。请关闭游戏并确认目录可写，再重新应用。') from error
        finally:
            staged.unlink(missing_ok=True)
        return '翻译已应用。需要换回时请点「还原原版」。'
