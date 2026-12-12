import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from game_plugins.latale.formats import verify_ldt_rewrite
from game_plugins.latale.workspace import Workspace as LegacyWorkspace
from test_workspace import ldt
from universal_translator.server import Server
from universal_translator.workspace import Workspace


def mod_fixture(namespace='example'):
    data = BytesIO()
    with ZipFile(data, 'w') as archive:
        root = f'assets/{namespace}/lang/'
        archive.writestr(root + 'en_us.json', json.dumps({'block.wall': 'Wall Sign',
                         'item.tomato': 'Tomato', 'item.crop': 'Crop', 'block.crop': 'Crop'}))
        archive.writestr(root + 'zh_cn.json', json.dumps({'item.tomato': '番茄', 'item.crop': '作物', 'block.crop': '作物'}))
    return data.getvalue()


class Model(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        batch = json.loads(body['messages'][1]['content'])
        self.server.requests.append((self.path, body['model'], batch))
        result = {'batchId': batch['batchId'], 'translations': [
            {'id': e['id'], 'translation': '墙面告示牌' if e['id'].endswith('block.wall') else '新作物'}
            for e in batch['entries']
        ]}
        data = json.dumps({'choices': [{'message': {'content': json.dumps(result)}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)


class UniversalTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.workspace = Workspace(self.path / 'workspace.sqlite3')

    def service(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_http_reader_writer_and_provider_round_trip(self):
        model = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        model.requests = []
        endpoint = self.service(model)
        origin = self.service(Server(0, self.workspace))

        def post(path, value):
            data = value if isinstance(value, bytes) else json.dumps(value).encode()
            with urlopen(Request(origin + '/api/' + path, data=data, headers={'Origin': origin})) as response:
                return json.load(response)

        with self.assertRaises(HTTPError) as bad:
            urlopen(Request(origin + '/api/settings', data=b'{}', headers={'Origin': 'https://example.org'}))
        self.assertEqual(bad.exception.code, 403)
        bad.exception.close()
        resource = post('upload?plugin=minecraft-lang&name=example.jar', mod_fixture())['id']
        post('settings', {'address': endpoint + '/v1', 'model': 'first'})
        path = 'translate?resource=' + resource
        self.assertEqual(post(path, {'keys': []}), {'count': 1})
        self.assertEqual(post(path, {'keys': []}), {'count': 0})
        post('settings', {'address': endpoint + '/secondary', 'model': 'next'})
        self.assertEqual(post(path, {'keys': ['example/item.crop']}), {'count': 1})
        self.assertEqual([(path, model) for path, model, _ in model.requests],
                         [('/v1/chat/completions', 'first'), ('/secondary/chat/completions', 'next')])
        reopened = Workspace(self.workspace.path)
        _, output = reopened.export(resource)
        with ZipFile(BytesIO(output)) as archive:
            names = json.loads(archive.read('assets/example/lang/zh_cn.json'))
            self.assertEqual(names, {'block.wall': '墙面告示牌', 'item.crop': '新作物'})
            self.assertEqual(json.loads(archive.read('pack.mcmeta'))['pack']['pack_format'], 15)

    def test_latale_import_writeback_and_reuse(self):
        source = ldt('퀘스트 %d', '퀘스트 %d', '감옥')
        resource = self.workspace.add('latale-ldt', 'MAP_INFO.LDT', source)
        legacy_path = self.path / 'legacy.sqlite3'
        legacy = LegacyWorkspace(legacy_path)
        input_path = self.path / 'MAP_INFO.LDT'
        input_path.write_bytes(source)
        legacy.scan(input_path)
        legacy.edit_translation(legacy.entries(None, '', 0, 10)[0]['id'], '任务 %d')
        self.assertEqual(self.workspace.import_latale(legacy_path)['translations'], 2)
        _, output = self.workspace.export(resource)
        verify_ldt_rewrite(source, output, {(0, 0): '任务 %d', (1, 0): '任务 %d'})
        revised = self.workspace.add('latale-ldt', 'MAP_INFO.LDT', ldt('퀘스트 %d', '새 퀘스트 %d'))
        rows = self.workspace.entries(revised)
        self.assertEqual([row['translation'] for row in rows], ['任务 %d', None])

    def test_terms_and_failed_retranslation(self):
        resource = self.workspace.add('minecraft-lang', 'example.jar', mod_fixture())
        self.workspace.save_term(resource, 'Tomato', '西红柿')
        self.workspace.save_term(resource, 'Tomato', '番茄', shared=True)
        rows = [row for row in self.workspace.entries(resource) if row['source'] == 'Tomato']
        self.assertEqual(self.workspace.matching_terms(resource, rows), [{'source': 'Tomato', 'translation': '西红柿'}])
        latale = self.workspace.add('latale-ldt', 'MAP_INFO.LDT', ldt('감옥'))
        self.assertFalse(any(t['source'] == 'Tomato' for t in self.workspace.glossary(latale)))
        key = rows[0]['key']
        self.workspace.edit(resource, key, '西红柿', 0)
        with self.assertRaisesRegex(ValueError, '遗漏'):
            self.workspace.translate(resource, [key], lambda request: {'batchId': request['batchId'], 'translations': []})
        saved = next(r for r in self.workspace.entries(resource) if r['key'] == key)
        self.assertEqual(saved['translation'], '西红柿')
