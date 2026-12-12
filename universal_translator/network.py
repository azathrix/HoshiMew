"""Process-wide network preferences. A running editor has exactly one user data directory."""

import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

DEFAULTS = dict(ai='system', downloads='system', proxy='', mirrors=[], connections=4)
_config = DEFAULTS
_lock = threading.Lock()


def validate(data):
    if not isinstance(data, dict):
        raise ValueError('无效的网络设置')
    out = {k: data.get(k, v) for k, v in DEFAULTS.items()}
    modes = (out['ai'], out['downloads'])
    if any(m not in ('system', 'direct', 'custom') for m in modes):
        raise ValueError('请选择代理模式')
    if type(out['connections']) is not int or not 1 <= out['connections'] <= 8:
        raise ValueError('并行连接数应为 1 到 8')
    if not isinstance(out['mirrors'], list) or len(out['mirrors']) > 6:
        raise ValueError('最多设置 6 个镜像')
    if not isinstance(out['proxy'], str) or ('custom' in modes and not out['proxy']):
        raise ValueError('请填写 HTTP 代理地址')
    for url, proxy in [(out['proxy'], True), *((m, False) for m in out['mirrors'])]:
        if proxy and not url:
            continue
        if not isinstance(url, str) or not re.fullmatch(r'[!-~]{1,400}', url) or '\\' in url:
            raise ValueError('请检查网址格式')
        u = urlsplit(url)
        if not u.hostname or u.username is not None or u.query or u.fragment or '?' in url or '#' in url:
            raise ValueError('请填写不带账号、密码或查询参数的地址')
        if u.port == 0:
            raise ValueError('端口无效')
        if proxy:
            if u.scheme != 'http' or not u.port or u.path not in ('', '/'):
                raise ValueError('请填写 HTTP 代理，例如 http://127.0.0.1:7890')
        elif (
            (u.scheme != 'https' and not (u.scheme == 'http' and local(u.hostname)))
            or '{' in url
            or '}' in url
        ):
            raise ValueError('镜像请填写 HTTPS 前缀，本机镜像可使用 HTTP')
    out['proxy'] = out['proxy'].rstrip('/')
    out['mirrors'] = list(dict.fromkeys(m.rstrip('/') + '/' for m in out['mirrors']))
    return out


def local(host):
    return host in ('localhost', '127.0.0.1', '::1')


def settings():
    return dict(_config, mirrors=list(_config['mirrors']))


def configure(root, data=None):
    global _config
    path = Path(root) / 'network.json'
    with _lock:
        if data is None:
            _config = DEFAULTS
            if path.is_file():
                _config = validate(json.loads(path.read_bytes()))
        else:
            updated = validate(data)
            tmp = path.with_suffix('.' + uuid4().hex)
            try:
                tmp.write_text(json.dumps(updated, ensure_ascii=False), encoding='utf8')
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
            _config = updated
        return settings()


class ExplicitProxy(ProxyHandler):
    # Handle each redirected request too. Never silently fall back to a direct connection.
    def __init__(self, config, group):
        super().__init__({})
        self.mode = config[group]
        self.proxy = config['proxy']

    def http_open(self, request):
        if self.mode == 'custom' and not local(urlsplit(request.full_url).hostname):
            request.set_proxy(urlsplit(self.proxy).netloc, 'http')

    https_open = http_open


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != 'https' or dest.username is not None:
            raise ValueError('下载重定向不安全')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener(url, group, redirects, config=None):
    config = config or _config
    if local(urlsplit(url).hostname):
        handler = ProxyHandler({})
    elif config[group] == 'system':
        handler = ProxyHandler()
    else:
        handler = ExplicitProxy(config, group)
    return build_opener(handler, redirects)


def cli_env():
    cfg = _config
    env = os.environ.copy()
    if cfg['ai'] != 'system':
        for name in list(env):
            if name.lower() in ('all_proxy', 'http_proxy', 'https_proxy'):
                del env[name]
        if cfg['ai'] == 'custom':
            for name in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'):
                env[name] = cfg['proxy']
            env['NO_PROXY'] = env['no_proxy'] = 'localhost,127.0.0.1,::1'
    return env


def fetch(url, config, headers=None, timeout=15):
    request = Request(
        url,
        headers={
            'User-Agent': 'HoshiMew/1',
            'Cache-Control': 'no-cache',
            'Accept-Encoding': 'identity',
            **(headers or {}),
        },
    )
    return opener(url, 'downloads', Redirects(), config).open(request, timeout=timeout)
