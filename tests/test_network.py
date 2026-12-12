import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from universal_translator import downloads, network, project_ai, update_feed


class FakeOrigin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server
        value = self.headers.get('Range')
        state.calls.append((self.path, value))
        if self.path.startswith('http://ai.invalid/'):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"proxy":true}')
            return
        content = state.data
        if self.path.startswith('/bad/'):
            content = b'x' * len(content)
        partial = value and not state.ignore_range
        start, end = map(int, value[6:].split('-')) if partial else (0, len(content) - 1)
        self.send_response(206 if partial else 200)
        if partial:
            self.send_header('Content-Range', f'bytes {start}-{end}/{len(content)}')
        self.send_header('Content-Length', str(end - start + 1))
        self.end_headers()
        if state.drop or self.path.startswith('/break/'):
            end = start + 34
        self.wfile.write(content[start : end + 1])


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(network, '_config', network.DEFAULTS))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        server = self.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeOrigin)
        server.calls = []
        server.data = bytes(range(256)) * 90
        server.drop = server.ignore_range = False
        self.base = 'http://127.0.0.1:' + str(server.server_port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def get(self):
        data = self.server.data
        return (
            downloads.Transfer(self.root)
            .download(self.base + '/data', len(data), hashlib.sha256(data).hexdigest(), 'sha256')
            .read_bytes()
        )

    def test_restart_and_resume(self):
        self.server.drop = True
        with self.assertRaisesRegex(ValueError, '保留进度'):
            self.get()
        self.server.drop = False
        self.assertEqual(self.get(), self.server.data)
        self.assertEqual(self.server.calls[-1][1], f'bytes=35-{len(self.server.data) - 1}')

    def test_switch_mirror_and_resume(self):
        network.configure(self.root, {'mirrors': [self.base + '/break']})
        self.assertEqual(self.get(), self.server.data)
        self.assertEqual(len(self.server.calls), 2)
        self.assertIn('bytes=35-', self.server.calls[1][1])

    def test_corrupt_mirror_is_never_installed(self):
        network.configure(self.root, {'mirrors': [self.base + '/bad']})
        self.assertEqual(self.get(), self.server.data)
        self.assertEqual(self.server.calls[-1], ('/data', None))

    def test_segmented_and_non_range_servers(self):
        with patch.object(downloads, 'BLOCK', 4096):
            for ignore in (True, False):
                self.server.ignore_range = ignore
                self.server.data += b'!'
                self.assertEqual(self.get(), self.server.data)
                self.assertTrue(any(header for _, header in self.server.calls))
                self.server.calls.clear()

    def test_proxy_is_scoped_and_local_bypass(self):
        network.configure(self.root, {'ai': 'custom', 'proxy': self.base, 'downloads': 'direct'})
        self.assertTrue(project_ai.request('http://ai.invalid/models')['proxy'])
        self.assertEqual(network.cli_env()['HTTPS_PROXY'], self.base)
        self.assertEqual(network.configure(self.root)['proxy'], self.base)
        self.assertEqual(self.get(), self.server.data)
        self.assertEqual(self.server.calls[-1][0], '/data')
        for invalid in [
            {'proxy': 'http://user:pass@example.com:80'},
            {'mirrors': ['http://example.org']},
            {'connections': 32},
            {'ai': 'custom'},
        ]:
            with self.assertRaises(ValueError):
                network.validate(invalid)

    def test_desktop_feed_accepts_only_official_relative_name(self):
        sha = 'a' * 86 + '=='
        raw = f'version: 1.3.2\nfiles:\n  - url: HoshiMew-Setup-1.3.2-x64.exe\n    sha512: {sha}\n    size: 123\n'.encode()
        self.assertNotIn('https:', json.dumps(update_feed.parse_feed(raw)))
        with self.assertRaises(ValueError):
            update_feed.parse_feed(raw.replace(b'HoshiMew-', b'https://bad.invalid/'))
