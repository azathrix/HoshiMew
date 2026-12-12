"""Resumable, hash-pinned transfers shared by official plugins and the desktop updater."""

import hashlib
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.error import HTTPError

from . import network

BLOCK = 4 * 1024 * 1024
BUFFER = 64 * 1024
ERRORS = (OSError, HTTPException, ValueError)


def metadata(url, limit, config=None):
    try:
        with network.fetch(url, config or network.settings()) as response:
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError('更新清单超过限制')
            return raw
    except HTTPError as exc:
        raise ValueError(f'GitHub 返回 HTTP {exc.code}，请检查代理或稍后重试') from None
    except (OSError, HTTPException):
        raise ValueError('无法连接 GitHub，请检查网络和下载代理') from None


class Transfer:
    def __init__(self, root):
        self.root = root / 'downloads'
        self.lock = threading.Lock()
        self.progress = {}
        self.stopping = threading.Event()

    def download(self, url, size, digest, algorithm):
        with self.lock:
            config = network.settings()
            targets = [m + url for m in config['mirrors']] + [url]
            self.progress = dict(total=size, received=0, source='', switches=0)
            folder = self.root / digest
            folder.mkdir(parents=True, exist_ok=True)
            try:
                return self._transfer(folder, targets, size, digest, algorithm, config)
            except Exception:
                self.progress = dict(self.progress, failed=True)
                raise

    def _transfer(self, folder, targets, size, digest, algorithm, config):
        dest = folder / 'verified'
        if dest.exists():
            with dest.open('rb') as src:
                if dest.stat().st_size == size and hashlib.file_digest(src, algorithm).hexdigest() == digest:
                    self.progress.update(received=size, source='校验缓存')
                    return dest
            dest.unlink()

        def clear():
            for part in folder.glob('*.part'):
                part.unlink()

        def receive(sources):
            segments = [(i, min(i + BLOCK, size)) for i in range(0, size, BLOCK)]
            if (folder / 'whole.part').exists():
                segments = [(0, size)]
            guard = threading.Lock()
            rejected = set()
            counts = {}

            def segment(bounds):
                if self.stopping.is_set():
                    raise InterruptedError('下载已暂停')
                start, end = bounds
                piece = folder / ('whole.part' if len(segments) == 1 else f'{start}.part')
                have = piece.stat().st_size if piece.exists() else 0
                if have > end - start:
                    piece.unlink()
                    have = 0
                with guard:
                    counts[start] = have
                    self.progress['received'] = sum(counts.values())
                if have == end - start:
                    return piece
                for index, url in sources:
                    if self.stopping.is_set():
                        raise InterruptedError('下载已暂停')
                    with guard:
                        if index in rejected and index != sources[-1][0]:
                            continue
                        label = 'GitHub' if index == len(targets) - 1 else f'镜像 {index + 1}'
                        self.progress['source'] = label
                    offset = start + have
                    ranged = offset > 0 or end < size
                    headers = {'Range': f'bytes={offset}-{end - 1}'} if ranged else {}
                    try:
                        response = network.fetch(url, config, headers, 12)
                    except ERRORS:
                        response = None
                    if response is not None:
                        with response:
                            if response.status == 200 and len(segments) == 1:
                                # This source ignored Range. Never append its full body to a partial file.
                                have = 0
                                offset = 0
                            if response.status == 200 and len(segments) > 1:
                                self.progress['rangeUnsupported'] = True
                            valid = (response.status == 200 and len(segments) == 1) or (
                                response.status == 206
                                and response.headers.get('Content-Range')
                                == f'bytes {offset}-{end - 1}/{size}'
                            )
                            if valid and response.headers.get('Content-Length', str(end - offset)) == str(
                                end - offset
                            ):
                                began = time.monotonic()
                                initial = have
                                with piece.open('ab' if have else 'wb') as output:
                                    while start + have < end:
                                        if self.stopping.is_set():
                                            raise InterruptedError('下载已暂停')
                                        try:
                                            raw = response.read1(min(BUFFER, end - start - have))
                                        except ERRORS:
                                            break
                                        if not raw:
                                            break
                                        output.write(raw)
                                        have += len(raw)
                                        with guard:
                                            counts[start] = have
                                            self.progress['received'] = sum(counts.values())
                                        elapsed = time.monotonic() - began
                                        if (
                                            index != sources[-1][0]
                                            and elapsed > 10
                                            and have - initial < elapsed * 65536
                                        ):
                                            break
                                if start + have == end:
                                    return piece
                    with guard:
                        if index not in rejected:
                            rejected.add(index)
                            self.progress['switches'] += 1
                raise ValueError('下载中断，已保留进度。检查代理和镜像后重试。')

            with ThreadPoolExecutor(max_workers=config['connections']) as pool:
                return list(pool.map(segment, segments))

        sources = list(enumerate(targets))
        for _ in range(2):
            try:
                parts = receive(sources)
            except ValueError:
                if size <= BLOCK or (folder / 'whole.part').exists():
                    raise
                # Fall back to a single stream if only non-Range sources are reachable.
                if not self.progress.get('rangeUnsupported'):
                    raise
                (folder / 'whole.part').touch()
                parts = receive(sources)
            tmp = folder / 'assembled.tmp'
            try:
                with tmp.open('wb') as out:
                    for part in parts:
                        with part.open('rb') as src:
                            shutil.copyfileobj(src, out)
                with tmp.open('rb') as src:
                    valid = (
                        tmp.stat().st_size == size
                        and hashlib.file_digest(src, algorithm).hexdigest() == digest
                    )
                if valid:
                    os.replace(tmp, dest)
                    clear()
                    return dest
            finally:
                tmp.unlink(missing_ok=True)
            # A partial file from a corrupt mirror must not poison the official retry.
            clear()
            self.progress.update(received=0, switches=self.progress['switches'] + 1)
            sources = sources[-1:]
        raise ValueError('安装包校验失败，已清除损坏的分片')
