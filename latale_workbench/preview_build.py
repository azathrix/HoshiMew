import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path

from .formats import file_digest
from .game_preview import ARCHIVE, PREVIEW_FOLDER, spf_header
from .preview_xml import BARY, REVIEWED_XML_MANIFEST, XML_MANIFEST, XML_PREFIX, patch_ui_xml
from .workspace import Workspace, publish_directory, write_json


def read_report(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def resource_path(value: str, prefix: str, suffix: str) -> Path:
    if (not value.startswith(prefix) or not value.upper().endswith(suffix)
            or not value.isascii() or len(value) > 127 or re.search(r'[:\\\r\n]', value)
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError(f'无效的测试包资源路径 {value}')
    return Path(value)


def tool_call(executable: Path, *arguments) -> None:
    result = subprocess.run([str(executable), *(str(argument) for argument in arguments)],
                            capture_output=True, encoding='utf-8', errors='replace', timeout=120,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f'{executable.name} 校验或打包失败\n{detail[-1200:]}')


def contents(folder: Path) -> dict[str, str]:
    return {path.relative_to(folder).as_posix().upper(): file_digest(path)
            for path in folder.rglob('*') if path.is_file()}


def build_game_preview(delivery: Path) -> Path:
    delivery = delivery.resolve(strict=True)
    return assemble_game_preview(delivery.parent, delivery.parent / PREVIEW_FOLDER, delivery, True, (),
                                 include_reviewed_xml=True)


def build_selected_game_preview(package: Path, target: Path, *, include_text: bool, include_images: bool,
                                xml_paths: tuple[str, ...], workspace: Workspace | None = None,
                                delivery: Path | None = None) -> Path:
    release = package.parent
    if include_text and delivery is None:
        report = read_report(package / 'validation.json')
        delivery = release / Path(report['delivery']).name
    if not include_text:
        delivery = None
    return assemble_game_preview(release, target, delivery, include_images, xml_paths, workspace=workspace,
                                 include_reviewed_xml=include_text and include_images and not xml_paths)


def assemble_game_preview(release: Path, target: Path, delivery: Path | None, include_images: bool,
                          xml_paths: tuple[str, ...], *, workspace: Workspace | None = None,
                          include_reviewed_xml: bool = False) -> Path:
    images = release / 'images'
    source = read_report(release / 'source-verification.json')

    archives = {item['archive']: item['sha256'] for item in read_report(images / 'archives.json')['archives']}
    official = images / 'archives' / ARCHIVE
    decoder = release / 'latale-spf.exe'
    packer = release.parent.parent / 'tools/cvoice_overlay.exe'
    if not packer.is_file():
        raise ValueError(f'缺少 CVOICE 打包器 {packer}')
    if (file_digest(official) != archives[ARCHIVE]
            or file_digest(decoder) != source['decoder']['sha256']):
        raise ValueError('原版 CVOICE.SPF 或 SPF 工具的指纹校验失败')
    original_header = spf_header(official)
    installed = {ARCHIVE: archives[ARCHIVE], 'ROWID.SPF': source['encryptedSha256'],
                 BARY: archives[BARY]}
    with tempfile.TemporaryDirectory(prefix='.cvoice-preview-', dir=release) as temporary:
        staging = Path(temporary)
        overlay = staging / 'overlay'
        additions = {}

        def add(path: Path, destination: Path, sha256: str) -> None:
            if file_digest(path) != sha256:
                raise ValueError(f'已验收资源的内容发生变化 {path.name}')
            name = destination.as_posix().upper()
            if name in additions:
                raise ValueError(f'测试包出现重复资源 {name}')
            target_path = overlay / name
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target_path)
            additions[name] = sha256

        if delivery is not None:
            report = read_report(delivery / 'validation.json')
            if (any(report.get(key) != 0 for key in ('pendingTexts', 'formatFailures', 'structureFailures'))
                    or report['clientVersion'] != source['clientVersion']
                    or report['sourceSha256'] != source['plaintextSha256']):
                raise ValueError('请选择当前韩服版本通过离线验收的文本交付目录')
            for key, sha256 in report['ldtSha256'].items():
                path = resource_path(key, 'DATA/LDT/', '.LDT')
                add(delivery / 'LDT' / path, path, sha256)
            if len(additions) != report['tables'] or not additions:
                raise ValueError('交付目录内的 LDT 数量与验收报告不一致')
        text_files = len(additions)
        if include_images:
            for asset in read_report(images / 'image-patch-validation.json')['assets']:
                archive, relative = asset['file'].split('/', 1)
                if archive not in ('BARY', 'CVOICE'):
                    raise ValueError(f'测试包尚未关联 {archive} 的原版资源指纹')
                path = resource_path(relative, 'DATA/', '.PNG')
                if file_digest(images / 'originals' / asset['file']) != asset['sourceSha256']:
                    raise ValueError(f'图片原件指纹校验失败 {asset["file"]}')
                add(images / 'patches' / asset['file'], path, asset['outputSha256'])
        image_files = len(additions) - text_files
        xml_cells = 0
        xml_files = len(xml_paths)
        reviewed = release / REVIEWED_XML_MANIFEST
        if include_reviewed_xml and not xml_paths and reviewed.is_file():
            manifest = read_report(reviewed)
            if manifest['barySha256'] != archives[BARY]:
                raise ValueError('标准应用包的 UI 文案与当前版本的 BARY.SPF 不匹配')
            xml_files = len(manifest['files'])
            for key, asset in manifest['files'].items():
                path = resource_path(key, XML_PREFIX, '.XML')
                data = (images / 'originals' / 'BARY' / path).read_bytes()
                if hashlib.sha256(data).hexdigest() != asset['sourceSha256']:
                    raise ValueError(f'UI XML 原件指纹校验失败：{key}')
                translations = asset['translations']
                output, changes = patch_ui_xml(data, translations, complete=False)
                if (changes != asset['cells'] or set(changes) != set(translations)
                        or not changes or hashlib.sha256(output).hexdigest() != asset['outputSha256']):
                    raise ValueError(f'标准应用包的 UI 文案回读不一致：{key}')
                name = path.as_posix().upper()
                if name in additions:
                    raise ValueError(f'测试包出现重复资源 {name}')
                target_path = overlay / path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(output)
                additions[name] = asset['outputSha256']
                xml_cells += sum(changes.values())
        if xml_paths and workspace is not None and workspace.settings().get('ui_xml_release'):
            xml_output = staging / 'workspace-xml'
            manifest = workspace.build_ui_xml(xml_output, xml_paths)
            if manifest['barySha256'] != archives[BARY]:
                raise ValueError('工作区 UI XML 与当前游戏版本的 BARY.SPF 不匹配')
            for key, asset in manifest['files'].items():
                path = resource_path(key, XML_PREFIX, '.XML')
                add(xml_output / path, path, asset['outputSha256'])
                xml_cells += asset['cells']
        elif xml_paths:
            manifest = read_report(release / XML_MANIFEST)
            if manifest['barySha256'] != archives[BARY]:
                raise ValueError('UI XML 译文与当前版本的 BARY.SPF 不匹配')
            for key in xml_paths:
                path = resource_path(key, XML_PREFIX, '.XML')
                if key not in manifest['files']:
                    raise ValueError(f'没有可用的 UI XML 译文：{key}')
                asset = manifest['files'][key]
                data = (images / 'originals' / 'BARY' / path).read_bytes()
                if hashlib.sha256(data).hexdigest() != asset['sourceSha256']:
                    raise ValueError(f'UI XML 原件指纹校验失败：{key}')
                output, changes = patch_ui_xml(data, manifest['translations'])
                digest = hashlib.sha256(output).hexdigest()
                cells = sum(changes.values())
                if digest != asset['outputSha256'] or cells != asset['cells'] or not cells:
                    raise ValueError(f'UI XML 译文校验失败：{key}')
                name = path.as_posix().upper()
                if name in additions:
                    raise ValueError(f'测试包出现重复资源 {name}')
                target_path = overlay / name
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(output)
                additions[name] = digest
                xml_cells += cells
        if not additions:
            raise ValueError('请至少选择一种要打入的翻译资源')

        paths = staging / 'paths.txt'
        paths.write_text(''.join(f'{name}\n' for name in sorted(additions)), encoding='ascii')
        original_folder = staging / 'original'
        tool_call(decoder, 'unpack', official, '--output', original_folder)
        expected = contents(original_folder)
        if len(expected) != original_header.entries:
            raise ValueError('原版 CVOICE.SPF 解包条数不匹配')
        expected.update(additions)

        bundle = staging / PREVIEW_FOLDER
        bundle.mkdir()
        output = bundle / ARCHIVE
        tool_call(packer, official, overlay, paths, output)
        tool_call(decoder, 'verify', output)
        readback = staging / 'readback'
        tool_call(decoder, 'unpack', output, '--output', readback)
        header = spf_header(output)
        if (header.version, header.encrypted, header.file_id, header.entries) != (
                original_header.version, original_header.encrypted, original_header.file_id, len(expected)):
            raise ValueError('回读测试包的版本、文件编号、加密状态或资源条数不一致')
        if contents(readback) != expected:
            raise ValueError('测试包解包回读内容与验收资源不一致')

        validation = {
            'clientVersion': source['clientVersion'], 'originalHeader': asdict(original_header),
            'previewHeader': asdict(header), 'installedSha256': installed,
            'previewSha256': file_digest(output), 'verifiedTextFiles': text_files,
            'ldtFingerprint': report.get('ldtFingerprint') if delivery is not None else None,
            'verifiedImageFiles': image_files, 'verifiedXmlFiles': xml_files,
            'verifiedXmlCells': xml_cells, 'verifiedPayloads': len(expected),
            'originalEntriesRetainingResourceIds': original_header.entries,
            'delivery': str(delivery) if delivery is not None else None, 'inGameTested': False,
        }
        write_json(bundle / 'validation.json', validation)
        if not target.exists():
            return publish_directory(bundle, target)
        output.replace(target / ARCHIVE)
        write_json(target / 'validation.json', validation)
        return target
