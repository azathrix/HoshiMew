import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

from .formats import DEFAULT_CONFIG, DEFAULT_CONFIG_SETTING, file_digest
from .workspace import XML_LOCATION, Workspace, publish_directory, resource_match, validate_resource_translation, write_json


def build_delivery(database: Path, parent: Path, *, ldt_only: bool = False) -> Path:
    database = database.resolve(strict=True)
    parent = parent.resolve(strict=True)
    current = Workspace(database)
    scope = 'ldt' if ldt_only else None
    if sum(current.counts(scope)[:2]):
        raise ValueError('仍有待翻译文本，无法生成完整离线验收包')

    with tempfile.TemporaryDirectory(prefix='.latale-delivery-', dir=parent) as temporary:
        staging = Path(temporary) / 'release'
        staging.mkdir()
        backup = staging / 'workspace.sqlite3'
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as original:
            with closing(sqlite3.connect(backup)) as copy:
                original.backup(copy)

        workspace = Workspace(backup)
        settings = workspace.settings()
        if 'source' not in settings and (ldt_only or 'ui_xml_release' not in settings):
            raise ValueError('请先扫描韩服资源')
        config_copy = config_digest = source = source_digest = None
        if 'source' in settings:
            config_setting = settings.get('config')
            if not config_setting or not settings.get('config_sha256'):
                raise ValueError('请先用选定的字段配置重新扫描，记录交付范围')
            config = DEFAULT_CONFIG if config_setting == DEFAULT_CONFIG_SETTING else Path(config_setting)
            config_copy = staging / 'TranslateConfig.json'
            shutil.copyfile(config, config_copy)
            config_digest = file_digest(config_copy)
            if config_digest != settings['config_sha256']:
                raise ValueError('字段配置已变更，请重新扫描')

            source = Path(settings['source'])
            if source.is_dir() and parent.is_relative_to(source):
                raise ValueError('请选择韩服输入目录之外的输出位置')
            source_digest = file_digest(source) if source.is_file() else None
            if settings.get('source_sha256', source_digest) != source_digest:
                raise ValueError('扫描使用的 SPF 已变更，请重新扫描')
        xml_release = None if ldt_only else settings.get('ui_xml_release')
        if xml_release and parent.is_relative_to(
                Path(xml_release, 'images', 'originals', 'BARY').resolve()):
            raise ValueError('请选择 UI XML 原件目录之外的输出位置')

        with workspace.connect() as db:
            if [row[0] for row in db.execute('PRAGMA integrity_check')] != ['ok']:
                raise ValueError('译文数据库完整性检查失败')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('译文数据库存在失效的资源或文本引用')
            expected_tables = dict(db.execute(f'SELECT {XML_LOCATION}, count(*) FROM files GROUP BY 1'))
            expected_cells = dict(db.execute(f'SELECT {XML_LOCATION}, count(*) FROM locations GROUP BY 1'))
            unique = pending = 0
            errors = []
            for key, original, translation, has_ldt, has_xml in db.execute(f'''
                SELECT t.id,t.source,t.translation,
                    EXISTS (SELECT 1 FROM locations WHERE text_id=t.id AND NOT ({XML_LOCATION})),
                    EXISTS (SELECT 1 FROM locations WHERE text_id=t.id AND {XML_LOCATION}) AND ?
                FROM texts t
                WHERE EXISTS (SELECT 1 FROM locations l WHERE l.text_id=t.id AND {resource_match(scope, 'l.path')})''',
                (not ldt_only,)):
                unique += 1
                if translation is None:
                    pending += 1
                    continue
                try:
                    validate_resource_translation(original, translation, has_ldt, has_xml)
                except ValueError as error:
                    errors.append(f'{key} {error}')
            if pending:
                raise ValueError(f'仍有 {pending} 条待翻译文本')
            if errors:
                raise ValueError(f'有 {len(errors)} 条格式检查失败，首条为 {errors[0]}')

        resources = {}
        tables = cells = 0
        if source is not None:
            ldt_path, tables, cells = workspace.build_ldt(staging, require_complete=True, config_path=config_copy)
            if ldt_path is None or (tables, cells) != (expected_tables.get(0, 0), expected_cells.get(0, 0)):
                raise ValueError('输出 LDT 未完整覆盖扫描时记录的资源和文本位置')
            ldt_path = publish_directory(ldt_path, staging / 'LDT')
            resources = {path.relative_to(ldt_path).as_posix(): file_digest(path)
                         for path in sorted(ldt_path.rglob('*')) if path.is_file() and path.suffix.upper() == '.LDT'}
            if len(resources) != tables:
                raise ValueError('生成的 LDT 文件数量与校验结果不一致')
        xml = {}
        if xml_release:
            xml = workspace.build_ui_xml(staging / 'XML')
            xml_counts = len(xml['files']), sum(file['cells'] for file in xml['files'].values())
            if xml_counts != (expected_tables.get(1, 0), expected_cells.get(1, 0)):
                raise ValueError('输出 UI XML 未完整覆盖扫描时记录的控件')
        glossary = staging / 'glossary.json'
        workspace.export_glossary(glossary)
        write_json(staging / 'validation.json', {
            'clientVersion': settings.get('client_version' if source is not None else 'ui_xml_client_version'),
            'resourceVersion': settings.get('resource_version'),
            'source': str(source) if source else None, 'sourceSha256': source_digest, 'configSha256': config_digest,
            'uniqueTexts': unique, 'pendingTexts': 0, 'formatFailures': 0,
            'tables': tables, 'cells': cells, 'structureFailures': 0,
            'ldtFingerprint': workspace.ldt_fingerprint() if source is not None else None,
            'workspaceSha256': file_digest(backup), 'glossarySha256': file_digest(glossary),
            'ldtSha256': resources,
            **({'uiXml': xml} if xml else {}),
        })
        return publish_directory(staging, parent / f'LaTale-verified-{uuid.uuid4().hex[:8]}')
