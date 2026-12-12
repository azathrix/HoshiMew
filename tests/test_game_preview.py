import os
import struct
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from game_plugins.latale import game_preview as preview
from game_plugins.latale.formats import SPF_ENCRYPTED, file_digest
from game_plugins.latale.workspace import write_json


def sample_spf(path, payload, *, encrypted=True):
    version = 126012000 | (SPF_ENCRYPTED if encrypted else 0)
    path.write_bytes(payload + bytes(140) + struct.pack('<II128xI', 140, 13, version))


@unittest.skipUnless(os.name == 'nt', 'SPF temporary replacement runs on Windows')
class GamePreviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.game = Path(directory.name).resolve() / 'game'
        self.game.mkdir()
        self.package = Path(directory.name).resolve() / 'package'
        self.package.mkdir()
        self.original = self.game / preview.ARCHIVE
        self.translated = self.package / preview.ARCHIVE
        sample_spf(self.original, b'original')
        sample_spf(self.translated, b'translated')
        (self.game / preview.CLIENT).touch()
        (self.game / 'ROWID.SPF').touch()
        (self.game / 'BARY.SPF').touch()
        self.before = self.original.read_bytes()
        self.after = self.translated.read_bytes()
        self.metadata = {
            'originalHeader': asdict(preview.spf_header(self.original)),
            'previewHeader': asdict(preview.spf_header(self.translated)),
            'installedSha256': {name: file_digest(self.game / name)
                                for name in (preview.ARCHIVE, 'ROWID.SPF', 'BARY.SPF')},
            'previewSha256': file_digest(self.translated),
        }
        write_json(self.package / 'validation.json', self.metadata)

    def test_applies_and_keeps_translation_until_manual_restore(self):
        self.assertIn('翻译已应用', preview.apply_preview(self.game, self.package))
        self.assertEqual(self.original.read_bytes(), self.after)
        self.assertIn('已经应用', preview.apply_preview(self.game, self.package))
        self.assertEqual(self.original.read_bytes(), self.after)
        self.assertTrue(preview.recover_preview(self.game))
        self.assertEqual(self.original.read_bytes(), self.before)
        self.assertFalse(preview.recover_preview(self.game))

    def test_reapplies_different_selection_and_keeps_original_backup(self):
        preview.apply_preview(self.game, self.package)
        sample_spf(self.translated, b'different selection')
        self.metadata['verifiedXmlFiles'] = 1
        self.metadata['previewSha256'] = file_digest(self.translated)
        write_json(self.package / 'validation.json', self.metadata)
        self.assertIn('翻译已应用', preview.apply_preview(self.game, self.package))
        self.assertEqual(self.original.read_bytes(), self.translated.read_bytes())
        self.assertTrue(preview.recover_preview(self.game))
        self.assertEqual(self.original.read_bytes(), self.before)

    def test_failed_reapply_keeps_previous_translation_and_recovery(self):
        preview.apply_preview(self.game, self.package)
        sample_spf(self.translated, b'different selection')
        self.metadata['previewSha256'] = file_digest(self.translated)
        write_json(self.package / 'validation.json', self.metadata)
        replace = os.replace

        def block_game_file(source, destination):
            if destination == self.original:
                raise PermissionError('locked')
            return replace(source, destination)

        with patch.object(preview.os, 'replace', side_effect=block_game_file):
            with self.assertRaisesRegex(ValueError, '无法写入 CVOICE.SPF'):
                preview.apply_preview(self.game, self.package)
        self.assertEqual(self.original.read_bytes(), self.after)
        self.assertTrue(preview.recover_preview(self.game))
        self.assertEqual(self.original.read_bytes(), self.before)

    def test_mismatched_encryption_is_rejected(self):
        sample_spf(self.translated, b'translated', encrypted=False)
        self.metadata['previewHeader'] = asdict(preview.spf_header(self.translated))
        self.metadata['previewSha256'] = file_digest(self.translated)
        write_json(self.package / 'validation.json', self.metadata)
        with self.assertRaisesRegex(ValueError, '加密状态不匹配'):
            preview.check_package(self.game, self.package)
        self.assertEqual(self.original.read_bytes(), self.before)

    def test_recovery_never_overwrites_newer_game_files(self):
        with preview.transaction_directory(self.game) as folder:
            backup = folder / 'original.spf'
            backup.write_bytes(self.before)
            write_json(folder / 'transaction.json', {
                'originalSha256': file_digest(backup), 'previewSha256': file_digest(self.translated),
            })
        self.original.write_bytes(b'newer release')
        with self.assertRaisesRegex(ValueError, '当前文件已保留'):
            preview.recover_preview(self.game)
        self.assertEqual(self.original.read_bytes(), b'newer release')
        self.assertEqual(backup.read_bytes(), self.before)
        self.original.write_bytes(self.after)
        self.assertTrue(preview.recover_preview(self.game))
        self.assertEqual(self.original.read_bytes(), self.before)
