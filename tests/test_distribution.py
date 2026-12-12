import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from universal_translator import latale_annotations, project_formats, text_cli


class DistributionTests(unittest.TestCase):
    def test_public_build_without_local_spf(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(sys, 'frozen', True, create=True),
            patch.object(sys, '_MEIPASS', folder, create=True),
            patch.dict(os.environ, GAME_TRANSLATOR_SPF_TOOLS=''),
        ):
            latale_annotations.known_buttons.cache_clear()
            self.addCleanup(latale_annotations.known_buttons.cache_clear)
            self.assertEqual(latale_annotations.known_buttons(), {})
            with self.assertRaisesRegex(ValueError, 'GAME_TRANSLATOR_SPF_TOOLS'):
                project_formats.native_tool('latale-spf.exe')
            os.environ['GAME_TRANSLATOR_SPF_TOOLS'] = folder
            tool = Path(folder, 'latale-spf.exe')
            tool.touch()
            self.assertEqual(project_formats.native_tool(tool.name), tool)

    def test_cli_input_is_data_and_model_is_validated(self):
        with patch.object(text_cli, 'invoke') as invoke:
            with self.assertRaises(ValueError):
                text_cli.translate({'engine': 'opencode-cli', 'model': '--flag'}, '', {}, 10)
            invoke.assert_not_called()
            invoke.return_value = '{"type":"error","message":"private"}'
            with self.assertRaisesRegex(ValueError, 'OpenCode 未能'):
                text_cli.translate({'engine': 'opencode-cli', 'model': 'provider/test'}, '', {}, 10)

    def test_desktop_icon(self):
        root = Path(__file__).resolve().parents[1] / 'universal_translator'
        with Image.open(root / 'app.ico') as icon:
            self.assertTrue({(16, 16), (32, 32), (256, 256)} <= icon.ico.sizes())
        with Image.open(root / 'web/hoshimew.png') as logo:
            self.assertEqual(logo.size, (512, 512))
            self.assertEqual(logo.mode, 'RGBA')
