import argparse
import hmac
import json
import os
import sqlite3
import shutil
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request
from zipfile import BadZipFile

from . import network
from .update_feed import UpdateFeed
from .editor import Editor
from .plugins import PLUGINS
from .workspace import Workspace


WEB = Path(__file__).with_name('web')
STATIC = {
    '/network.js': ('network.js', 'text/javascript'),
    '/network.css': ('network.css', 'text/css'),
    '/updates.js': ('updates.js', 'text/javascript'),
    '/plugin-store.js': ('plugin-store.js', 'text/javascript'),
    '/plugin-store.css': ('plugin-store.css', 'text/css'),
    '/workbench.js': ('workbench.js', 'text/javascript'),
    '/workbench.css': ('workbench.css', 'text/css'),
    '/hoshimew.png': ('hoshimew.png', 'image/png'),
    '/': ('index.html', 'text/html'),
    '/settings.js': ('settings.js', 'text/javascript'),
    '/label-editor.js': ('label-editor.js', 'text/javascript'),
    '/workflow.js': ('workflow.js', 'text/javascript'),
    '/workflow.css': ('workflow.css', 'text/css'),
    '/model-center.js': ('model-center.js', 'text/javascript'),
    '/task-queue.js': ('task-queue.js', 'text/javascript'),
    '/app.js': ('app.js', 'text/javascript'),
    '/batch-translation.js': ('batch-translation.js', 'text/javascript'),
    '/image-review.js': ('image-review.js', 'text/javascript'),
    '/image-view.js': ('image-view.js', 'text/javascript'),
    '/docking.js': ('docking.js', 'text/javascript'),
    '/studio.css': ('studio.css', 'text/css'),
    '/style.css': ('style.css', 'text/css'),
}
from .server_prompt import INSTRUCTIONS


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Provider:
    def __init__(self, workspace):
        self.workspace = workspace
        self.key = os.environ.get('GAME_TRANSLATOR_API_KEY', '')
        self.lock = Lock()

    def configure(self, data):
        address = data['address'].strip().rstrip('/')
        model = data['model'].strip()
        url = urlsplit(address)
        if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('请输入服务基础地址，例如 http://127.0.0.1:11434/v1')
        if not model:
            raise ValueError('请输入模型名')
        with self.lock:
            previous = self.workspace.settings().get('address')
            self.workspace.configure(address, model)
            if 'key' in data:
                self.key = data['key'].strip()
            elif previous and previous != address:
                self.key = ''

    def __call__(self, batch):
        with self.lock:
            settings = self.workspace.settings()
            key = self.key
        if not settings.get('address') or not settings.get('model'):
            raise ValueError('请先保存翻译服务地址和模型')
        body = {
            'model': settings['model'],
            'messages': [{'role': 'system', 'content': INSTRUCTIONS},
                         {'role': 'user', 'content': json.dumps(batch, ensure_ascii=False)}],
        }
        address = settings['address']
        endpoint = address if address.endswith('/chat/completions') else address + '/chat/completions'
        request = Request(endpoint, data=json.dumps(body).encode('utf-8'),
                          headers={'Content-Type': 'application/json'})
        if key:
            request.add_header('Authorization', 'Bearer ' + key)
        try:
            with network.opener(endpoint, 'ai', NoRedirect()).open(request, timeout=90) as response:
                payload = json.loads(response.read(2_000_000))
        except HTTPError as error:
            raise ValueError(f'翻译服务返回 HTTP {error.code}，请检查服务配置') from None
        except (URLError, TimeoutError):
            raise ValueError('无法连接翻译服务，或服务响应超时') from None
        try:
            content = payload['choices'][0]['message']['content'].strip()
            if content.startswith('```') and content.endswith('```'):
                content = content.split('\n', 1)[1][:-3].strip()
            return json.loads(content)
        except (KeyError, TypeError, IndexError, AttributeError, ValueError):
            raise ValueError('翻译服务未返回可解析的 JSON 译文') from None


class Server(ThreadingHTTPServer):
    def __init__(self, port, workspace, desktop_token=''):
        super().__init__(('127.0.0.1', port), Handler)
        self.workspace = workspace
        network.configure(workspace.path.parent)
        self.updates = UpdateFeed(workspace.path.parent)
        self.provider = Provider(workspace)
        self.editor = Editor(workspace)
        self.desktop_token = desktop_token


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, status, payload, media='application/json', filename=None):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if media == 'application/json' else payload
        self.send_response(status)
        self.send_header('Content-Type', media + ('; charset=utf-8' if media != 'application/octet-stream' else ''))
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'")
        if filename:
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename, safe=''))
        self.end_headers()
        self.wfile.write(body)

    def body_length(self, limit):
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length <= limit:
            raise ValueError('文件为空或超过此入口的大小上限')
        return length

    def body(self, limit):
        length = self.body_length(limit)
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError('上传未完成')
        return data

    def import_legacy(self, workspace):
        remaining = self.body_length(384 * 1024 * 1024)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.sqlite3'
            with path.open('wb') as target:
                while remaining:
                    chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError('上传未完成')
                    target.write(chunk)
                    remaining -= len(chunk)
            return workspace.import_latale(path)

    def do_GET(self):
        self.route('GET')

    def do_POST(self):
        self.route('POST')

    def route(self, method):
        address = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') != address:
            self.reply(403, {'error': '请使用本机 127.0.0.1 地址打开工作台'})
            return
        if self.server.desktop_token and not hmac.compare_digest(
                self.headers.get('X-Workbench-Token', '').encode(), self.server.desktop_token.encode()):
            self.reply(403, {'error': '请从桌面程序打开工作台'})
            return
        if method == 'POST' and self.headers.get('Origin') != f'http://{address}':
            self.reply(403, {'error': '请求必须来自工作台页面'})
            return
        url = urlsplit(self.path)
        args = {key: values[0] for key, values in parse_qs(url.query).items()}
        db = self.server.workspace
        provider = self.server.provider
        resource = args.get('resource', '')
        try:
            if self.server.desktop_token and url.path.startswith('/updates/'):
                feed = self.server.updates
                if method == 'GET' and url.path == '/updates/latest.yml':
                    value = feed.check()
                elif method == 'POST' and url.path == '/updates/start':
                    value = feed.start(json.loads(self.body(1024))['version'])
                elif method == 'GET' and url.path == '/updates/status':
                    value = feed.status()
                elif method == 'GET' and feed.file and url.path == '/updates/' + feed.info['path']:
                    with feed.file.open('rb') as stream:
                        self.send_response(200)
                        self.send_header('Content-Length', str(os.fstat(stream.fileno()).st_size))
                        self.send_header('Content-Type', 'application/octet-stream')
                        self.send_header('Cache-Control', 'no-store')
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile)
                    return
                else:
                    self.reply(404, {'error': '更新包尚未就绪'})
                    return
            elif url.path.startswith('/api/editor/'):
                action = url.path.rsplit('/', 1)[-1]
                fields = args if method == 'GET' else json.loads(self.body(6 * 1024**2 if action == 'plugin-import' else 256 * 1024))
                value = self.server.editor.dispatch(method, action, fields)
                if isinstance(value, bytes):
                    self.reply(200, value, 'image/png')
                    return
            elif method == 'GET':
                if url.path in STATIC:
                    filename, media = STATIC[url.path]
                    self.reply(200, (WEB / filename).read_bytes(), media)
                    return
                if url.path == '/api/export':
                    name, data = db.export(resource)
                    self.reply(200, data, 'application/octet-stream', name)
                    return
                if url.path == '/api/glossary-file':
                    data = json.dumps({'version': 1, 'terms': db.glossary(resource)}, ensure_ascii=False, indent=2)
                    self.reply(200, data.encode('utf-8'), 'application/octet-stream', 'glossary.json')
                    return
                if url.path == '/api/health':
                    value = {'app': 'universal-game-translator', 'version': 1}
                elif url.path == '/api/state':
                    value = {
                        'plugins': {k: {'name': p.name, 'extensions': p.extensions, 'help': p.help}
                                    for k, p in PLUGINS.items()},
                        'resources': db.resources(), 'settings': db.settings(),
                    }
                elif url.path == '/api/resource':
                    value = {'entries': db.entries(resource), 'terms': db.glossary(resource)}
                else:
                    self.reply(404, {'error': '页面不存在'})
                    return
            elif url.path == '/api/upload':
                value = {'id': db.add(args['plugin'], args['name'], self.body(200 * 1024 * 1024))}
            elif url.path == '/api/legacy':
                value = self.import_legacy(db)
            else:
                data = json.loads(self.body(128 * 1024))
                if not isinstance(data, dict):
                    raise ValueError('请求必须是对象')
                if url.path == '/api/settings':
                    provider.configure(data)
                    value = db.settings()
                elif url.path == '/api/translate':
                    keys = data.get('keys', [])
                    if not isinstance(keys, list) or any(not isinstance(k, str) for k in keys):
                        raise ValueError('无效的条目选择')
                    value = {'count': db.translate(resource, keys, provider)}
                elif url.path == '/api/edit':
                    db.edit(resource, data['key'], data['translation'], data['revision'])
                    value = {'saved': True}
                elif url.path == '/api/term':
                    db.save_term(resource, data['source'], data['translation'], data.get('shared') is True)
                    value = {'saved': True}
                else:
                    self.reply(404, {'error': '操作不存在'})
                    return
            self.reply(200, value)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (BadZipFile, sqlite3.DatabaseError):
            self.reply(400, {'error': '无法读取文件，请核对模组压缩包或 SQLite 工作区副本'})
        except (KeyError, TypeError, AttributeError):
            self.reply(400, {'error': '请求缺少有效字段'})
        except (ValueError, RuntimeError) as error:
            self.reply(400, {'error': str(error)})
        except OSError:
            self.reply(500, {'error': '无法读取或写入本机工作区'})


def main():
    parser = argparse.ArgumentParser(description='HoshiMew · 星喵译坊')
    parser.add_argument('--port', type=int, default=int(os.environ.get('GAME_TRANSLATOR_PORT', '18765')))
    default_data = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'share')) / 'GameTranslator'
    parser.add_argument('--data', type=Path,
                        default=Path(os.environ.get('GAME_TRANSLATOR_DATA', default_data)))
    parser.add_argument('--open', action='store_true', help='启动后在本机浏览器打开页面')
    parser.add_argument('--desktop', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    token = os.environ.pop('GAME_TRANSLATOR_DESKTOP_TOKEN', '') if args.desktop else ''
    if args.desktop and not token:
        parser.error('桌面入口需要会话凭证')
    with Server(args.port, Workspace(args.data / 'workspace.sqlite3'), token) as server:
        if args.desktop:
            def watch_parent():
                sys.stdin.buffer.read()
                server.shutdown()

            Thread(target=watch_parent, daemon=True).start()
            print(f'READY {server.server_port}', flush=True)
        else:
            print(f'星喵译坊 HoshiMew http://127.0.0.1:{server.server_port}', flush=True)
            if args.open:
                webbrowser.open(f'http://127.0.0.1:{server.server_port}')
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.updates.transfer.stopping.set()
            server.editor.store.transfer.stopping.set()
            project = server.editor.p
            if project and project.worker:
                with project.task_lock:
                    project.stopping.set()
                    project.event.set()
                    writing = project.activity and project.activity.finalizing
                # Let a game-file replacement/restore reach its transaction boundary.
                # Other operations resume from their last committed batch.
                project.worker.join(None if writing else 5)


if __name__ == '__main__':
    main()
