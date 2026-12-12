import base64
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from game_plugins.latale import spf
from game_plugins.package_plugins import REPOSITORY, ROOT, bundle
from test_workspace import ldt
from universal_translator import plugin_store as store
from universal_translator import project_formats as fmt
from universal_translator.project import Project
from universal_translator.project_ai import Credentials
from universal_translator.project_build import build
from universal_translator.workspace import Workspace


class PluginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(fmt, 'DEVELOPMENT', False))
        for table in (fmt.ADAPTERS, fmt.PROFILES, fmt.PLUGINS, fmt.READERS):
            self.enterContext(patch.dict(table))
        self.restart()

    def restart(self):
        for key in ('minecraft', 'latale'):
            adapter = fmt.ADAPTERS.pop(key, None)
            fmt.PROFILES.pop(key, None)
            if adapter:
                for reader in adapter.READERS:
                    fmt.READERS.pop(reader, None)
        fmt.PLUGINS.clear()
        self.manager = store.PluginStore(self.root)
        self.addCleanup(self.cleanup_plugins, self.manager)

    @staticmethod
    def cleanup_plugins(manager):
        for folder in manager.folders:
            folder.cleanup()
        for name in list(sys.modules):
            if name.startswith('game_plugins._installed_'):
                sys.modules.pop(name, None)

    def local(self, game):
        data = base64.b64encode((REPOSITORY / (game + '.zip')).read_bytes()).decode()
        return self.manager.dispatch('plugin-import', {'archive': data})

    def update(self):
        path = self.root / 'minecraft'
        path.mkdir()
        with ZipFile(REPOSITORY / 'minecraft.zip') as z:
            for name in z.namelist():
                (path / name).write_bytes(z.read(name))
        manifest = path / 'plugin.json'
        item = json.loads(manifest.read_bytes())
        item['version'] = '1.1.0'
        manifest.write_text(json.dumps(item), 'utf8')
        item, raw = bundle(manifest)
        catalog = json.dumps({'schema': 1, 'plugins': [item]}).encode()
        with patch.object(store, 'download', side_effect=[catalog, raw]) as get:
            report = self.manager.dispatch('plugin-refresh', {})
            self.assertTrue(next(p for p in report['items'] if p['id'] == 'minecraft')['upgrade'])
            result = self.manager.dispatch('plugin-install', item)
            self.assertEqual([c.args[0] for c in get.call_args_list], ['catalog.json', 'minecraft.zip'])
            self.assertTrue(next(p for p in result['items'] if p['id'] == 'minecraft')['pending'])
        return item

    def test_clean_install_update_restart_and_rollback(self):
        self.assertFalse(fmt.ADAPTERS)
        self.assertEqual(set(self.local('minecraft')['profiles']), {'minecraft'})
        self.assertNotIn('ldt', fmt.READERS)
        self.update()
        self.assertEqual(self.manager.loaded['minecraft']['version'], '1.0.0')
        self.restart()
        self.assertEqual(self.manager.loaded['minecraft']['version'], '1.1.0')
        self.manager.dispatch('plugin-rollback', {'id': 'minecraft'})
        self.restart()
        self.assertEqual(self.manager.loaded['minecraft']['version'], '1.0.0')

    def test_reinstall_same_version_preserves_rollback(self):
        self.local('minecraft')
        item = self.update()
        raw = self.manager.package(item).read_bytes()
        self.manager.dispatch('plugin-import', {'archive': base64.b64encode(raw).decode()})
        self.manager.dispatch('plugin-rollback', {'id': 'minecraft'})
        self.restart()
        self.assertEqual(self.manager.loaded['minecraft']['version'], '1.0.0')

    def test_broken_update_recovers_prior_installation(self):
        self.local('minecraft')
        item = self.update()
        self.manager.package(item).write_bytes(b'partial')
        self.restart()
        self.assertEqual(self.manager.loaded['minecraft']['version'], '1.0.0')
        self.assertIn('回退', self.manager.errors[0])

    def test_offline_restart_and_uninstall_preserve_project(self):
        self.local('latale')
        game = self.root / 'game'
        game.mkdir()
        (game / 'MAP_INFO.LDT').write_bytes(ldt('항구'))
        p = Project.create(
            self.root / 'project',
            'test',
            game,
            'latale',
            Workspace(self.root / 'db'),
            Credentials(self.root / 'keys'),
        )
        p.scan()
        row = p.page({})['rows'][0]
        p.edit({**row, 'target': '港口'}, 'edit')
        self.manager.dispatch('plugin-remove', {'id': 'latale'})
        self.restart()
        with self.assertRaisesRegex(ValueError, '安装'):
            p.settings()
        self.local('latale')
        self.restart()
        self.assertEqual(p.page({})['rows'][0]['target'], '港口')
        build(p)
        self.assertTrue((Path(p.last_output) / 'MAP_INFO.LDT').is_file())

    def test_reject_corruption_untrusted_import_and_bad_api(self):
        item = self.manager.catalog['minecraft']
        with patch.object(store, 'download', return_value=b'truncated'):
            with self.assertRaisesRegex(ValueError, '校验失败'):
                self.manager.dispatch('plugin-install', item)
        with self.assertRaisesRegex(ValueError, '官方清单'):
            self.manager.dispatch('plugin-import', {'archive': 'AAAA'})
        with self.assertRaisesRegex(ValueError, '接口不兼容'):
            store.unpack(dict(item, api=2), b'', self.root)
        with self.assertRaises(ValueError):
            self.manager.dispatch('plugin-install', {'id': '../minecraft', 'sha256': item['sha256']})
        self.assertEqual(self.manager.states, {})

    def test_invalid_archive_paths_are_not_written(self):
        output = io.BytesIO()
        with ZipFile(output, 'w') as package:
            for name in ('../bad.py', 'adapter.py', '__init__.py', 'plugin.json', 'LICENSE'):
                package.writestr(name, '')
        raw = output.getvalue()
        item = dict(
            self.manager.catalog['latale'], sha256=store.hashlib.sha256(raw).hexdigest(), size=len(raw)
        )
        with self.assertRaises(ValueError):
            store.unpack(item, raw, self.manager.root)
        self.assertFalse((self.root / 'bad.py').exists())

    def test_spf_roundtrip_replaces_changes_offsets_and_appends(self):
        for encrypted in (False, True):
            raw_version = 123456 | (0x80000000 if encrypted else 0)
            data = b'abcdef'
            records = spf.RECORD.pack(b'DATA/A', 0, 2, 13 << 24 | 1) + spf.RECORD.pack(
                b'DATA/B', 2, 4, 13 << 24 | 2
            )
            payload = spf._resource(data[:2], 0, raw_version) + spf._resource(data[2:], 2, raw_version)
            source = self.root / 'CVOICE.SPF'
            source.write_bytes(
                payload
                + spf._directory(records, encrypted)
                + struct.pack('<II128xI', len(records), 13, raw_version)
            )
            original = source.read_bytes()
            out = self.root / f'out-{encrypted}.spf'
            spf.overlay(source, out, {'DATA/A': b'longer', 'DATA/C': b'new'})
            self.assertEqual(source.read_bytes(), original)
            check = spf.Archive(out)
            self.assertEqual(check.header.encrypted, encrypted)
            with out.open('rb') as f:
                actual = {name: check.read(f, offset, size) for name, _, offset, size, _ in check.members()}
            self.assertEqual(actual, {'DATA/A': b'longer', 'DATA/B': b'cdef', 'DATA/C': b'new'})

    def test_distributable_archives_match_sources(self):
        for item in self.manager.catalog.values():
            key = item['id']
            expected, data = bundle(ROOT / key / 'plugin.json')
            self.assertEqual(item, expected)
            self.assertEqual(data, (REPOSITORY / (key + '.zip')).read_bytes())
