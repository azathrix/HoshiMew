import json
import struct
import tempfile
import unittest
from pathlib import Path

from game_plugins.latale.delivery import build_delivery
from game_plugins.latale.formats import (
    DATA_OFFSET, DEFAULT_CONFIG, DEFAULT_CONFIG_SETTING, SPF_ENCRYPTED, SPF_ENTRY, TOKENS,
    file_digest, read_config, replace_text, resource_tables, text_cells, verify_ldt_rewrite,
)
from game_plugins.latale.preview_xml import FIELD, XML_MANIFEST, build_ui_xml_manifest
from game_plugins.latale.source_audit import audit_resources
from game_plugins.latale.workspace import Workspace, text_id, write_json


def ldt(*texts):
    data = bytearray(DATA_OFFSET)
    data[:4] = b'HEAD'
    struct.pack_into('<II', data, 4, 2, len(texts))
    data[12:17] = b'_Name'
    data[76:82] = b'_Value'
    struct.pack_into('<II', data, 8204, 1, 3)
    for row, text in enumerate(texts):
        encoded = text.encode('cp949')
        data.extend(struct.pack('<IH', row + 1, len(encoded)) + encoded + struct.pack('<I', row + 40))
    return bytes(data) + b'\xaa\0UNKNOWN-LDT-FOOTER'


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.workspace = Workspace(self.root / 'workspace.sqlite3')
        self.source = self.root / 'ROWID.SPF'
        self.original = ldt('퀘스트 %d', '퀘스트 %d', '감옥')
        self.write_archive(self.original)

    def write_archive(self, data, name=b'DATA/LDT/SAMPLE.LDT', version=123):
        footer = struct.pack('<I', SPF_ENTRY.size) + bytes(132) + struct.pack('<I', version)
        self.source.write_bytes(data + SPF_ENTRY.pack(name, 0, len(data), 1) + footer)

    def ui_release(self):
        release = self.root / 'release'
        archive = release / 'images/archives/BARY.SPF'
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b'fixture BARY')
        key = 'DATA/INTERFACE/UI/TEST.XML'
        original = release / 'images/originals/BARY' / key
        original.parent.mkdir(parents=True)
        data = (
            '<?xml version="1.0" encoding="utf-16"?>\r\n<UI>'
            '<WINDOW ClassID="WNDID_CTRL_STATIC" InstanceID="007">'
            f'<SUB_ATTR {FIELD}="확인\\N다음" ATTR_BASE_COMMENT="메모"/>'
            '</WINDOW><WINDOW ClassID="WNDID_CTRL_STATIC" InstanceID="QuestText">'
            f'<SUB_ATTR {FIELD}="퀘스트 %d"/></WINDOW></UI>'
        )
        original.write_bytes(data.encode('utf-16'))
        write_json(release / 'source-verification.json', {'clientVersion': 'fixture'})
        report = build_ui_xml_manifest(release, {r'확인\N다음': r'确认\N下一项', '퀘스트 %d': '任务 %d'},
                                       file_digest(archive))
        write_json(release / XML_MANIFEST, report)
        return release, key

    def test_ui_xml_queue_retains_ldt_and_applies_workbench_edits(self):
        self.workspace.scan(self.source)
        self.workspace.edit_translation(text_id('퀘스트 %d'), '任务提示 %d')
        release, key = self.ui_release()
        self.assertEqual(self.workspace.scan_ui_xml(release), (1, 2, 0))
        self.assertEqual(self.workspace.counts(), [2, 0, 1])
        shared, = self.workspace.entries(None, 'QUESTTEXT', 0, 20, resource='xml')
        self.assertEqual((shared['row_id'], shared['translation']), ('QuestText', '任务提示 %d'))
        self.workspace.scan(self.source)
        self.assertEqual(len(self.workspace.entries(None, '', 0, 20, resource='xml')), 2)
        with self.assertRaisesRegex(ValueError, 'GBK'):
            self.workspace.edit_translation(text_id('퀘스트 %d'), '任务𠮷 %d')

        path = self.root / 'request.json'
        self.assertEqual(self.workspace.export(path, 10, resource='xml'), 1)
        request = json.loads(path.read_text(encoding='utf-8'))
        entry, = request['entries']
        self.assertEqual(entry['contexts'], [{'file': key, 'window': '007', 'field': FIELD}])
        self.assertEqual(entry['protectedTokens'], [r'\N'])
        self.assertFalse(entry['requiresGbk'])
        write_json(path, {'version': 1, 'batchId': request['batchId'], 'glossaryAdditions': [],
                          'translations': [{'id': entry['id'], 'translation': r'确认𠮷\N下一项'}]})
        self.assertEqual(self.workspace.import_result(path), (1, 0, 0))
        output = self.root / 'ui-output'
        manifest = self.workspace.build_ui_xml(output, (key,))
        self.assertEqual(manifest['files'][key]['cells'], 2)
        self.assertIn(r'确认𠮷\N下一项', (output / key).read_text(encoding='utf-16'))
        self.assertIn('任务提示 %d', (output / key).read_text(encoding='utf-16'))

    def test_ui_xml_only_delivery_and_rescan_preserve_existing_translation(self):
        release, key = self.ui_release()
        self.assertEqual(self.workspace.scan_ui_xml(release, use_drafts=True), (1, 2, 2))
        self.workspace.edit_translation(text_id('퀘스트 %d'), '任务说明 %d')
        self.assertEqual(self.workspace.scan_ui_xml(release, use_drafts=True), (1, 2, 0))
        delivery = build_delivery(self.workspace.path, self.root)
        manifest = json.loads((delivery / 'validation.json').read_text(encoding='utf-8'))
        self.assertEqual((manifest['tables'], manifest['clientVersion']), (0, 'fixture'))
        self.assertEqual(manifest['uiXml']['files'][key]['outputSha256'], file_digest(delivery / 'XML' / key))
        self.assertIn('任务说明 %d', (delivery / 'XML' / key).read_text(encoding='utf-16'))

    def test_round_trip_and_exact_source_cache(self):
        self.assertEqual(self.workspace.scan(self.source), (1, 3))
        original_scan = self.workspace.settings()
        self.assertEqual(self.workspace.counts(), [2, 0, 0])
        request_path = self.root / 'request.json'
        self.assertEqual(self.workspace.export(request_path, 1), 1)
        request = json.loads(request_path.read_text(encoding='utf-8'))
        entry, = request['entries']
        self.assertEqual(entry['source'], '퀘스트 %d')
        self.assertEqual(len(entry['contexts']), 2)
        self.assertEqual(request['resource']['resourceVersion'], '123')
        self.assertIn('퀘스트', {term['source'] for term in request['glossary']})
        self.assertEqual(self.workspace.counts(), [1, 1, 0])

        response_path = self.root / 'response.json'
        response = dict(version=1, batchId=request['batchId'],
                        translations=[dict(id=entry['id'], translation='任务 %d')],
                        glossaryAdditions=[dict(source='감옥', translation='监狱')])
        response_path.write_text(json.dumps(response), encoding='utf-8')
        self.assertEqual(self.workspace.import_result(response_path), (1, 0, 1))
        self.assertEqual(self.workspace.import_result(response_path), (0, 1, 0))
        self.assertEqual(self.workspace.counts(), [1, 0, 1])
        self.assertEqual(self.workspace.export(request_path, 100, True), 1)
        pending, = json.loads(request_path.read_text(encoding='utf-8'))['entries']
        self.assertEqual(pending['source'], '감옥')

        output, tables, cells = self.workspace.build_ldt(self.root)
        expected = b''
        pos = 0
        encoded = '任务 %d'.encode('gbk')
        for cell in list(text_cells(self.original))[:2]:
            expected += self.original[pos:cell.offset] + struct.pack('<H', len(encoded)) + encoded
            pos = cell.end
        expected += self.original[pos:]
        self.assertEqual((tables, cells), (1, 2))
        self.assertEqual((output / 'DATA/LDT/SAMPLE.LDT').read_bytes(), expected)
        self.assertEqual(next(resource_tables(self.source))[1], self.original)

        self.write_archive(ldt('새 퀘스트 %d', '퀘스트 %d', '감옥'), version=124)
        with self.assertRaisesRegex(ValueError, '重新扫描'):
            self.workspace.build_ldt(self.root)
        self.workspace.scan(self.source)
        self.assertEqual(self.workspace.counts(), [1, 1, 1])
        updated_scan = self.workspace.settings()
        self.assertEqual(updated_scan['resource_version'], '124')
        self.assertNotEqual(updated_scan['source_sha256'], original_scan['source_sha256'])

    def test_synced_term_revalidates_matches_and_changes_applied_text_fingerprint(self):
        data = ldt('Ely를 사용 %d', '엘리시아', '선택 %d Ely')
        self.write_archive(data)
        self.workspace.scan(self.source)
        self.workspace.edit_translation(text_id('Ely를 사용 %d'), '使用艾丽 %d')
        self.workspace.edit_translation(text_id('선택 %d Ely'), '选择 %d 艾丽')
        self.workspace.edit_translation(text_id('엘리시아'), '艾丽西亚')
        self.workspace.save_term('Ely', '艾丽', '')
        fingerprint = self.workspace.ldt_fingerprint()
        self.assertEqual(self.workspace.term_changes('Ely', '彩虹币 %s'), [])
        changes = self.workspace.term_changes('Ely', '彩虹币')
        self.assertEqual({row[3] for row in changes}, {'使用彩虹币 %d', '选择 %d 彩虹币'})
        self.workspace.edit_translation(text_id('Ely를 사용 %d'), '消耗艾丽 %d')
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.workspace.save_term('Ely', '彩虹币', '', synchronization=changes)
        changes = self.workspace.term_changes('Ely', '彩虹币')
        self.assertEqual(self.workspace.save_term('Ely', '彩虹币', '', synchronization=changes), 2)
        self.assertNotEqual(fingerprint, self.workspace.ldt_fingerprint())
        self.assertEqual(self.workspace.entries(None, '艾丽西亚', 0, 1)[0]['translation'], '艾丽西亚')

    def test_model_instruction_is_rejected_even_when_numbers_match(self):
        self.workspace.scan(self.source)
        with self.assertRaisesRegex(ValueError, '模型提示'):
            self.workspace.edit_translation(text_id('퀘스트 %d'), '完整且按顺序保留每一个 %d 标签。')

    def test_partial_invalid_response_rolls_back(self):
        self.workspace.scan(self.source)
        path = self.root / 'batch.json'
        self.workspace.export(path, 2)
        batch = json.loads(path.read_text(encoding='utf-8'))
        first, second = batch['entries']
        response = dict(version=1, batchId=batch['batchId'], glossaryAdditions=[], translations=[
            dict(id=second['id'], translation='监狱'), dict(id=first['id'], translation='任务'),
        ])
        path.write_text(json.dumps(response), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '第 2 条'):
            self.workspace.import_result(path)
        self.assertEqual(self.workspace.counts(), [0, 2, 0])

    def test_failed_rescan_preserves_workspace(self):
        self.workspace.scan(self.source)
        self.workspace.edit_translation(text_id('감옥'), '监狱')
        self.write_archive(self.original, b'../SAMPLE.LDT')
        with self.assertRaisesRegex(ValueError, '路径无效'):
            self.workspace.scan(self.source)
        self.assertEqual(self.workspace.counts(), [1, 0, 1])

    def test_encrypted_spf_requires_unpacked_ldt_for_rescan(self):
        self.workspace.scan(self.source)
        self.workspace.edit_translation(text_id('감옥'), '监狱')
        self.write_archive(self.original, b'\xc2', SPF_ENCRYPTED | 123)
        with self.assertRaisesRegex(ValueError, '新版加密 SPF .*LDT 目录'):
            self.workspace.scan(self.source)
        self.assertEqual(self.workspace.counts(), [1, 0, 1])
        folder = self.root / 'assets'
        folder.mkdir()
        (folder / 'SAMPLE.LDT').write_bytes(ldt('감옥', '새 퀘스트'))
        self.assertEqual(self.workspace.scan(folder), (1, 2))
        self.assertEqual(self.workspace.counts(), [1, 0, 1])

    def test_rescan_queues_cached_invalid_format_and_keeps_candidate(self):
        self.workspace.scan(self.source)
        key = text_id('퀘스트 %d')
        with self.workspace.connect() as db:
            db.execute('UPDATE texts SET translation=?, exported=1 WHERE id=?', ('旧任务', key))
        self.workspace.scan(self.source)
        self.assertEqual(self.workspace.counts(), [2, 0, 0])
        with self.workspace.connect() as db:
            entry = db.execute('SELECT candidate,reason FROM rejected_translations WHERE text_id=?', (key,)).fetchone()
        self.assertEqual(entry['candidate'], '旧任务')
        self.assertIn('格式占位符', entry['reason'])

    def test_audit_identifies_new_tables_and_invalid_configured_fields(self):
        old = self.root / 'old'
        new = self.root / 'new'
        old.mkdir()
        new.mkdir()
        (old / 'SAMPLE.LDT').write_bytes(self.original)
        (new / 'SAMPLE.LDT').write_bytes(self.original)
        (new / 'ADDED.LDT').write_bytes(ldt('새 퀘스트'))
        config = self.root / 'config.json'
        config.write_text(json.dumps({'version': 1, 'tables': {'SAMPLE': ['_Name', '_Value']}}), encoding='utf-8')
        audit = audit_resources(new, config, old)
        self.assertEqual(audit['entries']['SAMPLE.LDT']['invalidConfigured'], ['_Value'])
        self.assertTrue(audit['entries']['ADDED.LDT']['new'])
        self.assertEqual(audit['entries']['ADDED.LDT']['fields']['_Name']['examples'], ['새 퀘스트'])

    def test_level_markers_are_exported_and_must_survive_import(self):
        self.write_archive(ldt('Lv 3. 마법력 변화\\nLv.10 퀘스트 %d, SLv.1 달성, ULv.%d / %+dLv'))
        self.workspace.scan(self.source)
        path = self.root / 'batch.json'
        self.workspace.export(path, 1)
        batch = json.loads(path.read_text(encoding='utf-8'))
        entry, = batch['entries']
        self.assertEqual(entry['protectedTokens'], ['Lv 3.', '\\n', 'Lv.10', '%d', 'SLv.1', 'ULv.%d', '%+dLv'])
        self.assertEqual(entry['protectedNumbers'], ['3', '10', '1'])
        item = dict(id=entry['id'], translation='3级. 魔法力变化\\nLv.10 任务 %d，达成 SLv.1，ULv.%d / %+dLv')
        response = dict(version=1, batchId=batch['batchId'], translations=[item], glossaryAdditions=[])
        path.write_text(json.dumps(response), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '等级标记'):
            self.workspace.import_result(path)
        self.assertEqual(self.workspace.counts(), [0, 1, 0])
        item['translation'] = 'Lv 3. 魔法力变化\\nLv.10 任务 %d，达成 SLv.1，ULv.%d / %+dLv'
        path.write_text(json.dumps(response), encoding='utf-8')
        self.assertEqual(self.workspace.import_result(path), (1, 0, 0))

    def test_extended_printf_and_escaped_line_breaks(self):
        source = r'퀘스트 %2$*3$.*4$f %% %I64d CHORD-C#M\\n%s' + '\r\n'
        self.assertEqual(TOKENS.findall(source), ['%2$*3$.*4$f', '%%', '%I64d', 'CHORD-C#M',
                                                 r'\\n', '%s', '\r\n'])

    def test_translation_preserves_plain_percent_and_decimal(self):
        original = '회피율 1.5% 증가'
        self.write_archive(ldt(original))
        self.workspace.scan(self.source)
        key = text_id(original)
        with self.assertRaisesRegex(ValueError, '格式占位符'):
            self.workspace.edit_translation(key, '闪避率提高1.5')
        with self.assertRaisesRegex(ValueError, '改动了数字'):
            self.workspace.edit_translation(key, '闪避率提高1、5%')
        self.workspace.edit_translation(key, '闪避率提高1.5%')

    def test_translation_rejects_unexpected_japanese(self):
        self.workspace.scan(self.source)
        with self.assertRaisesRegex(ValueError, '新增了日语假名'):
            self.workspace.edit_translation(text_id('감옥'), '監獄です')

    def test_complete_build_and_rewritten_binary_structure(self):
        self.workspace.scan(self.source)
        with self.assertRaisesRegex(ValueError, '仍有待翻译'):
            self.workspace.build_ldt(self.root, require_complete=True)
        self.workspace.edit_translation(text_id('퀘스트 %d'), '任务 %d')
        self.workspace.edit_translation(text_id('감옥'), '监狱')
        output, tables, cells = self.workspace.build_ldt(self.root, require_complete=True)
        self.assertEqual((tables, cells), (1, 3))
        self.assertTrue((output / 'DATA/LDT/SAMPLE.LDT').is_file())

        first = next(text_cells(self.original))
        patched, _ = replace_text(self.original, iter([(first, '任务 %d')]))
        changed = {(first.row, first.column): '任务 %d'}
        verify_ldt_rewrite(self.original, patched, changed)
        mutated = bytearray(patched)
        mutated[DATA_OFFSET] ^= 1
        with self.assertRaisesRegex(ValueError, '行 ID'):
            verify_ldt_rewrite(self.original, bytes(mutated), changed)
        with self.assertRaisesRegex(ValueError, '文件尾'):
            verify_ldt_rewrite(self.original, patched[:-1] + b'!', changed)

        with self.workspace.connect() as db:
            db.execute('UPDATE locations SET row_id=10 WHERE row_number=0')
        with self.assertRaisesRegex(ValueError, '与扫描原文不一致'):
            self.workspace.build_ldt(self.root, require_complete=True)

    def test_bundled_config_is_stored_without_a_project_path(self):
        self.write_archive(self.original, b'DATA/LDT/MAP_INFO.LDT')
        config = read_config(DEFAULT_CONFIG)
        self.assertEqual(config['MAP_INFO'], {'_Name'})
        self.assertIn('_Map_Search', config['WORLD_MAP_STAGE'])
        self.assertNotIn('SOUND_EFFECT', config)
        self.assertEqual(self.workspace.scan(self.source, DEFAULT_CONFIG), (1, 3))
        self.assertEqual(self.workspace.settings()['config'], DEFAULT_CONFIG_SETTING)

        invalid = self.root / 'invalid.json'
        for content, message in (
            ('{\n"version":1,', '第 2 行'),
            ('{"version":1,"tables":{"MAP_INFO":["_Name","_Name"]}}', '重复的字段'),
            ('{"version":1,"tables":{"MAP_INFO":["_Name"],"MAP_INFO":["_Name"]}}', '重复定义'),
        ):
            invalid.write_text(content, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, message):
                self.workspace.scan(self.source, invalid)
        self.assertEqual(self.workspace.settings()['config'], DEFAULT_CONFIG_SETTING)

    def test_delivery_verifies_and_packages_complete_scanned_scope(self):
        config = self.root / 'config.json'
        config.write_text(json.dumps({'version': 1, 'tables': {'SAMPLE': ['_Name']}}), encoding='utf-8')
        self.workspace.scan(self.source, config)
        with self.assertRaisesRegex(ValueError, '仍有待翻译'):
            build_delivery(self.workspace.path, self.root)
        self.workspace.edit_translation(text_id('퀘스트 %d'), '任务 %d')
        self.workspace.edit_translation(text_id('감옥'), '监狱')
        release = build_delivery(self.workspace.path, self.root)
        report = json.loads((release / 'validation.json').read_text(encoding='utf-8'))
        self.assertEqual((report['tables'], report['cells'], report['uniqueTexts']), (1, 3, 2))
        self.assertEqual((report['pendingTexts'], report['formatFailures'], report['structureFailures']), (0, 0, 0))
        self.assertEqual(list(report['ldtSha256']), ['DATA/LDT/SAMPLE.LDT'])
        self.assertTrue((release / 'workspace.sqlite3').is_file())
        self.assertTrue((release / 'glossary.json').is_file())
        self.assertEqual((release / 'TranslateConfig.json').read_bytes(), config.read_bytes())
        with self.workspace.connect() as db:
            db.execute('DELETE FROM locations WHERE row_number=1')
        with self.assertRaisesRegex(ValueError, '缺少译文'):
            build_delivery(self.workspace.path, self.root)
        config.write_bytes(config.read_bytes() + b'\n')
        with self.assertRaisesRegex(ValueError, '字段配置已变更'):
            build_delivery(self.workspace.path, self.root)


if __name__ == '__main__':
    unittest.main()
