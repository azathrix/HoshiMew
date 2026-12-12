import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from http.client import IncompleteRead, RemoteDisconnected
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request

import numpy as np
from PIL import Image, UnidentifiedImageError

from . import image_matte, model_center, network, text_cli
from .server_prompt import INSTRUCTIONS


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RequestTooLarge(ValueError):
    """The endpoint rejected this request before producing a translation."""


class TemporaryModelError(ValueError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def request(url, data=None, key='', media='application/json', binary=False):
    ctx = model_center.current.get()
    if not ctx or data is None:
        return _request(url, data, key, media, binary)
    image = isinstance(data, bytes) or isinstance(data, dict) and 'messages' not in data
    if isinstance(data, dict) and not image and isinstance(data['messages'][0]['content'], list):
        label = 'verify' if model_center.purpose.get() == 'verify' else 'vision'
        preset = ctx.roles.get(label) or ctx.roles.get('vision')
        if preset:
            url = preset['address'].removesuffix('/chat/completions') + '/chat/completions'
            key = ctx.p.credentials.get('text', preset['address'])
            data = dict(data, model=preset['model'])
            if data['model'].startswith('deepseek-v4'):
                data['thinking'] = {'type': 'disabled'}
            else:
                data.pop('thinking', None)
        hint = ctx.options['prompts'].get(label, '')
        if hint:
            data = dict(data, messages=[{'role': 'system', 'content': hint}, *data['messages']])
    ctx.reserve(image=image)
    reply = _request(url, data, key, media, binary)
    if isinstance(reply, dict):
        usage = reply.get('usage') or {}
        tokens = usage.get('total_tokens') if isinstance(usage, dict) else None
        if type(tokens) is int and 0 < tokens < 10**9:
            ctx.count(tokens=tokens)
    return reply


def _request(url, data, key, media, binary):
    ctx = model_center.current.get()
    headers = {'Content-Type': media}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    payload = (
        data if data is None or isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    )
    try:
        with network.opener(url, 'ai', NoRedirect()).open(
            Request(url, data=payload, headers=headers), timeout=ctx.options['timeout'] if ctx else 180
        ) as response:
            raw = response.read(40_000_001)
    except HTTPError as exc:
        hint = {
            400: '请求参数或模型能力不匹配',
            401: '凭据无效或已过期',
            403: '凭据没有访问权限',
            404: '接口路径或模型不存在',
            405: '服务不支持此请求方式',
            413: '图片或请求过大',
            422: '服务拒绝了输入格式',
            429: '服务限流或额度不足',
        }.get(exc.code, '服务端出错' if exc.code >= 500 else '请求被拒绝')
        message = f'HTTP {exc.code} · {hint}'
        if exc.code == 413:
            raise RequestTooLarge(message) from None
        if exc.code in (408, 429, 500, 502, 503, 504):
            interval = exc.headers.get('Retry-After', '')
            # A long or date-based server cooldown is left for a later resume.
            delay = 60 if interval else 0
            if interval.isascii() and interval.isdigit() and len(interval) < 8:
                delay = int(interval)
            raise TemporaryModelError(message, delay) from None
        raise ValueError(message) from None
    except (URLError, TimeoutError, RemoteDisconnected, IncompleteRead, ConnectionResetError):
        raise TemporaryModelError('模型服务连接失败或超时') from None
    if len(raw) > 40_000_000:
        raise ValueError('模型返回的图片或文本超出大小上限')
    if binary:
        return raw
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError('服务未返回 JSON，请核对 API 地址和协议') from None


def address(value):
    url = urlsplit(value)
    if (
        url.scheme not in {'http', 'https'}
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError('请输入有效的 HTTP(S) 服务地址')
    return value.strip().rstrip('/')


class Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def dpapi(data, decrypt=False):
    buf = ctypes.create_string_buffer(data)
    src, out = Blob(len(data), ctypes.addressof(buf)), Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise ValueError('Windows 无法读取或保存此用户的模型密钥')
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


class Credentials:
    def __init__(self, root):
        self.root = Path(root)
        self.session = {}

    def path(self, kind, url):
        return self.root / (hashlib.sha256((kind + '\0' + url).encode()).hexdigest() + '.key')

    def save(self, kind, url, key):
        path = self.path(kind, url)
        if os.name == 'nt':
            path.parent.mkdir(parents=True, exist_ok=True)
            if key:
                tmp = path.with_suffix('.' + uuid.uuid4().hex)
                tmp.write_bytes(dpapi(key.encode()))
                tmp.replace(path)
            else:
                path.unlink(missing_ok=True)
        self.session[(kind, url)] = key

    def get(self, kind, url):
        if (kind, url) in self.session:
            return self.session[kind, url]
        path = self.path(kind, url)
        if os.name == 'nt' and path.exists():
            return dpapi(path.read_bytes(), True).decode()
        return ''


def ollama_cli(args, prompt=None):
    executable = shutil.which('ollama.exe' if os.name == 'nt' else 'ollama')
    if not executable:
        raise ValueError('找不到 Ollama CLI，请先安装 Ollama 并让 ollama 命令可用')
    try:
        result = subprocess.run(
            [executable, *args],
            input=prompt or '',
            env=network.cli_env(),
            capture_output=True,
            encoding='utf8',
            errors='replace',
            timeout=model_center.current.get().options['timeout'] if model_center.current.get() else 180,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired:
        raise TemporaryModelError('Ollama CLI 超时，请检查模型是否已加载或调小批次') from None
    if result.returncode:
        raise ValueError(f'Ollama CLI 返回 {result.returncode}，请检查本机服务与模型名称')
    return result.stdout.strip()


def translate_text(settings, key, batch):
    ctx = model_center.current.get()
    if ctx:
        return ctx.translate(_translate_text, settings, key, batch)
    return _translate_text(settings, key, batch)


def _translate_text(settings, key, batch):
    guide = batch.get('style', '')
    from .server_prompt import COMPACT_INSTRUCTIONS

    instruction = INSTRUCTIONS
    if batch.get('compact'):
        from .text_batches import compact_request
        batch = compact_request(batch)
        instruction = COMPACT_INSTRUCTIONS
    if batch.get('game') == 'minecraft':
        instruction += '\n按 Minecraft 简中和同模组参考译名翻译方块和物品。'
        if any('wall_sign' in row.get('context','') for row in batch.get('entries',[])):
            instruction += ' Wall Sign 按“墙上的＋同款告示牌名”翻译，修饰语修饰告示牌。'
    if guide:
        instruction += '\n本工程译风：' + guide
    if settings.get('engine') in text_cli.AGENTS:
        ctx = model_center.current.get()
        text = text_cli.translate(settings, instruction, batch, ctx.options['timeout'] if ctx else 180)
    elif settings.get('engine') == 'ollama-cli':
        model = settings['model']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,200}', model):
            raise ValueError('Ollama 模型名称无效')
        text = ollama_cli(
            ['run', '--format', 'json', '--hidethinking', model],
            instruction + '\n' + json.dumps(batch, ensure_ascii=False),
        )
    else:
        text = chat_completion(settings, key, batch, instruction)
    return parse_translations(text, batch)


def chat_completion(settings, key, batch, instruction):
    url = settings['address']
    endpoint = url if url.endswith('/chat/completions') else url + '/chat/completions'
    response = request(
        endpoint,
        {
            'model': settings['model'],
            'messages': [
                {'role': 'system', 'content': instruction},
                {'role': 'user', 'content': json.dumps(batch, ensure_ascii=False, separators=(',', ':'))},
            ],
        },
        key,
    )
    try:
        text = response['choices'][0]['message']['content'].strip()
    except (TypeError, KeyError, IndexError, AttributeError):
        raise ValueError('接口响应中缺少 Chat Completions 的消息正文，请核对协议和模型') from None
    return text


class BatchFormatError(ValueError):
    pass


def parse_translations(text, batch):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError('duplicate key')
            out[key] = value
        return out

    # Accept a single JSON object surrounded by markdown, never a second batch.
    try:
        result = json.loads(text[text.index('{'):text.rindex('}') + 1], object_pairs_hook=unique)
        items = result['translations']
    except (ValueError, KeyError, TypeError):
        raise BatchFormatError('模型未按批次协议返回含 translations 的 JSON 译文') from None
    if isinstance(items, dict):
        items = [{'id': k, 'translation': v} for k, v in items.items()]
    if result.get('batchId') != batch['batchId'] or not isinstance(items, list):
        raise BatchFormatError('模型返回的批次与请求不符')
    ids = {row['id'] for row in batch['entries']}
    values, duplicates = {}, set()
    for item in items:
        if not isinstance(item, dict):
            continue
        rid = item.get('id')
        if not isinstance(rid, str) or rid not in ids:
            continue
        if rid in values:
            duplicates.add(rid)
        values[rid] = item.get('translation')
    for rid in duplicates:
        values.pop(rid)
    return values


def list_models(settings, key):
    if settings.get('engine') in text_cli.AGENTS:
        return text_cli.models(settings['engine'])
    if settings.get('engine') == 'ollama-cli':
        return [line.split()[0] for line in ollama_cli(['list']).splitlines()[1:] if line.strip()]
    root = settings['address']
    for suffix in ('/chat/completions', '/images/edits', '/generate', '/models'):
        root = root.removesuffix(suffix)
    reply = request(root + '/models', key=key)
    items = reply.get('data') if isinstance(reply, dict) else None
    if not isinstance(items, list):
        raise ValueError('服务未提供兼容的模型目录，可手动输入模型后试译')
    return sorted(
        {
            item['id']
            for item in items
            if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id']
        }
    )


def diagnose(p, data, progress=lambda stage: None):
    from PIL import ImageDraw, ImageFont
    from . import project_formats as fmt

    kind = data['kind']
    if kind not in ('text', 'image'):
        raise ValueError('请选择文本或图片接口')
    info = dict(data['config'])
    cli = kind == 'text' and info.get('engine') in text_cli.ENGINES
    url = info['address'] = '' if cli else address(info['address'])
    key = '' if cli else info.pop('key', '') or p.credentials.get(kind, url)
    if data['test'] == 'models':
        return {'models': list_models(info, key)}
    if data['test'] != 'translate' or not info.get('model', '').strip():
        raise ValueError('试译前请输入模型名称')
    cfg = p.settings()
    source = '당근' if cfg['sourceLanguage'] == 'ko' else 'Carrot'
    row = None
    if data.get('entry'):
        with p.db() as db:
            row = db.execute(
                """SELECT e.id,e.asset,e.slot,e.source,e.rev,a.path,a.reader FROM entries e JOIN assets a ON a.id=e.asset
                WHERE e.id=? AND e.rev=? AND e.active=1 AND a.active=1""",
                (data['entry']['id'], data['entry']['rev']),
            ).fetchone()
        if not row or fmt.READERS[row['reader']].kind != kind:
            raise ValueError('试译条目已变化，请重新选择')
    if kind == 'text':
        source = row['source'] if row else source
        batch = dict(
            batchId=uuid.uuid4().hex,
            game=cfg['game'],
            sourceLanguage=cfg['sourceLanguage'],
            targetLanguage='zh-Hans',
            glossary=[
                {'source': t['source'], 'translation': t['target']}
                for t in p.terms()
                if t['source'].casefold() in source.casefold()
            ],
            entries=[
                dict(
                    id='1',
                    source=source,
                    context=row['path'] + ' · ' + row['slot'] if row else '物品名称',
                    protected=fmt.protected(row['reader'], source) if row else [],
                )
            ],
        )
        batch['style'] = str(data.get('guide', json.loads(cfg.get('textPolicy', '{}')).get('guide', '')))[
            :2000
        ]
        if row:
            from .auto_translate import references, restore_breaks

            with p.db() as db:
                batch['referenceOnly'] = references(db, [row])
        target = translate_text(info, key, batch).get('1')
        if row:
            if row['reader'] in ('ldt','ftb','ftb-lang','lang'):
                target = restore_breaks(source, target)
            fmt.validate(row['reader'], source, target)
        if not isinstance(target, str) or not target.strip():
            raise ValueError('文本模型返回了空译文')
        return {'source': source, 'target': target}
    if row:
        raw = p.blob(row['source']).read_bytes()
    else:
        sample = Image.new('RGB', (256, 128), '#eaf1fb')
        pen = ImageDraw.Draw(sample)
        pen.text((128, 64), 'START', anchor='mm', fill='#163866', font=ImageFont.load_default(size=32))
        buf = BytesIO()
        sample.save(buf, 'PNG')
        raw = buf.getvalue()
    args = (
        info,
        key,
        raw,
        row['path'] if row else '游戏开始按钮',
        p.terms() if row else [],
        '',
        lambda _: None,
        p.stopping.is_set,
        progress,
    )
    image = None
    result = {}
    from . import atlas_labels, image_pipeline

    smart = row and row['reader'] == 'png' and row['slot'] == 'image' and image_pipeline.enabled(cfg, info)
    if (smart or info.get('atlas')) and row:
        plan = {}
        if 'guide' in data:
            cfg['textPolicy'] = json.dumps({'guide': str(data['guide'])[:2000]})
        runner = image_pipeline.run if smart else atlas_labels.run
        with model_center.session(p, None, cfg) as preview:
            preview.stage = progress
            image = runner(p, cfg, *args, plan, None, text=data.get('text'))
        if plan.get('quality'):
            result['quality'] = plan['quality']
        if image:
            result['atlasGroups'] = len(plan['targets'])
            result['atlasStates'] = sum(map(len, plan['boxes']))
    if image is None:
        image = translate_image(*args)
    for name, data in [('source', raw), ('target', image)]:
        with Image.open(BytesIO(data)) as preview:
            preview.thumbnail((640, 640))
            buf = BytesIO()
            preview.save(buf, 'PNG')
            result[name] = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    return result


class LostTransparency(ValueError):
    pass


def png_bytes(data, original):
    with Image.open(BytesIO(original)) as src, Image.open(BytesIO(data)) as image:
        if image.width * image.height > 40_000_000:
            raise image_matte.ImageQualityError('返回图像像素过多')
        if image.width * src.height != image.height * src.width:
            raise image_matte.ImageQualityError(
                f'译图比例与原图不符（原图 {src.width}×{src.height}，译图 {image.width}×{image.height}）'
            )
        out = image.convert('RGBA')
        if out.size != src.size:
            out = out.resize(src.size, Image.Resampling.LANCZOS)
        coverage = np.asarray(src.convert('RGBA').getchannel('A'))
        clear = coverage < 16
        alpha = np.asarray(out.getchannel('A'))
        if (coverage.min() < 255 and alpha.min() == 255) or (
            clear.sum() >= 16 and (alpha[clear] > 240).mean() > 0.65
        ):
            raise LostTransparency('译图丢失了原图透明背景')
        buf = BytesIO()
        out.save(buf, 'PNG')
        return buf.getvalue()


def image_result(item):
    if item.get('b64_json'):
        try:
            return base64.b64decode(item['b64_json'], validate=True)
        except (ValueError, TypeError):
            raise ValueError('图片服务返回的 base64 图像数据无效') from None
    url = item.get('url', '')
    if urlsplit(url).scheme != 'https':
        raise ValueError('图片服务返回了无效的结果地址')
    return request(url, binary=True)


def read_remote(read, stopping, progress, phase='读取已生成任务'):
    ctx = model_center.current.get()
    retries = ctx.options['retries'] if ctx else 2
    if ctx and phase in ('翻译按钮名', '修正图片文字'):
        retries = 0
    for attempt in range(retries + 1):
        if stopping():
            raise InterruptedError('图片任务已暂停')
        try:
            return read()
        except TemporaryModelError as exc:
            if attempt == retries or exc.retry_after > 30:
                raise
            if ctx:
                ctx.count(retries=1)
            progress(f'{phase}时连接中断，自动重连 {attempt + 1}/{retries}')
            for _ in range(max(2**attempt, exc.retry_after)):
                if stopping():
                    raise InterruptedError('图片任务已暂停') from None
                time.sleep(1)


def translate_image(
    settings,
    key,
    source,
    context,
    terms,
    remote,
    checkpoint,
    stopping,
    progress=lambda stage: None,
    assigned=None,
):
    with Image.open(BytesIO(source)) as original:
        image = original.convert('RGBA')
    if image.getchannel('A').getbbox() is None:
        progress('源图完全透明，已沿用原图')
        return source
    colour = image_matte.key_colour(image)
    # For a bitmap we have no verified transcript. Sending arbitrary glossary
    # entries encourages image models to paint unrelated names into buttons.
    words = set(re.findall(r'[^\W_]+', Path(context).stem.casefold()))
    matched = [
        {'source': t['source'], 'target': t['target']} for t in terms if t['source'].casefold() in words
    ][:30]
    # Older checkpoints refer to transparent reference canvases. Fetch them before
    # deciding whether a new submission is necessary.
    keyed = bool(colour) and (not remote or remote.startswith('matte:'))
    if keyed:
        remote = remote.removeprefix('matte:')
    while True:
        if stopping():
            raise InterruptedError('图片任务已暂停')
        plate = image_matte.reference(image, colour) if keyed else image
        prompt = (
            '把图中的韩文或外文游戏文案翻译成简体中文，只编辑文字。保持每个图集单元的'
            '坐标、尺寸、顺序和状态，不移动或缩放主体；图标、特效、所有无文字位置逐像素保留。'
            '按原文翻译，不自行改写按钮功能；同一控件的不同状态使用相同译文。'
            '逐个辨认原图上的字，同一行列的普通、悬停、按下状态不得填入不同词语。'
            '无法辨认的小字保留原样，不猜测或补字。'
            + (
                '这是用于色键合成的不透明参考图。所有纯'
                + ('品红' if colour[0] else '绿色')
                + '底色和边缘混色都必须原样保留。禁止去底、绘制棋盘格或改变背景颜色。'
                if keyed
                else '保持画幅、原始背景和透明度。'
            )
            + '只输出译图。资源：'
            + context
            + ('\n仅当画面中有对应原词时采用：' + json.dumps(matched, ensure_ascii=False) if matched else '')
        )

        if assigned:
            prompt += (
                '\n严格按照下列原文和指定译文逐处替换，禁止自行翻译或添加文字。相同原文在所有状态使用同一译文。'
                + json.dumps(assigned, ensure_ascii=False)
            )

        def save_remote(value):
            checkpoint(('matte:' + value) if value and keyed else value)

        try:
            data = generate_image(
                settings,
                key,
                plate,
                prompt,
                remote,
                save_remote,
                stopping,
                progress,
                colour if keyed else None,
            )
            if stopping():
                raise InterruptedError('图片任务已暂停')
            progress('正在核对图集位置并还原透明通道' if keyed else '正在校验译图尺寸和透明通道')
            if keyed:
                with Image.open(BytesIO(data)) as result:
                    output = image_matte.restore(image, result, colour)
                buf = BytesIO()
                output.save(buf, 'PNG')
                return buf.getvalue()
            return png_bytes(data, source)
        except UnidentifiedImageError:
            checkpoint('')
            raise image_matte.ImageQualityError('图片服务返回的内容不是可读取的图像') from None
        except image_matte.ImageQualityError:
            checkpoint('')
            raise
        except LostTransparency:
            if not colour or keyed:
                raise
            progress('旧译图把透明背景画进了像素，自动改用色键参考图')
            remote, keyed = '', True
            checkpoint('matte:')


def generate_image(settings, key, image, prompt, remote, checkpoint, stopping, progress, colour):
    url = settings['address']
    ctx = model_center.current.get()
    if ctx and ctx.options['prompts'].get('image'):
        prompt += '\n' + ctx.options['prompts']['image']
    if settings.get('protocol') == 'grsai':
        side = settings.get('canvasSize', 1024)
        ratio = side / max(image.size)
        size = tuple(max(1, round(n * ratio)) for n in image.size)
        left, top = ((side - size[0]) // 2, (side - size[1]) // 2)
        canvas = Image.new(image.mode, (side, side), colour or (0, 0, 0, 0))
        canvas.paste(image.resize(size, Image.Resampling.LANCZOS), (left, top))
        reference = BytesIO()
        canvas.save(reference, 'PNG')
        url = url.removesuffix('/generate')
        progress('续查上次已提交的远端任务' if remote else '正在提交图片生成请求')
        if remote:
            task = {'id': remote, 'status': 'running'}
        else:
            task = request(
                url + '/generate',
                {
                    'model': settings['model'],
                    'prompt': prompt + ' 保持画布四周留白与原图主体坐标。',
                    'images': ['data:image/png;base64,' + base64.b64encode(reference.getvalue()).decode()],
                    'aspectRatio': f'{side}x{side}',
                    'background': 'opaque' if colour else 'transparent',
                    'quality': 'auto',
                    'replyType': 'async',
                    'outputFormat': 'png',
                },
                key,
            )
        task_id = remote
        for poll in range(240):
            if task.get('id') and str(task['id']) != task_id:
                task_id = str(task['id'])
                checkpoint(task_id)
            if task.get('status') == 'succeeded':
                progress('生成完成，正在读取译图')
                results = task.get('results')
                if not isinstance(results, list) or not results or not isinstance(results[0], dict):
                    raise ValueError('远端已结束，但响应缺少图片结果。请核对异步图片协议')
                data = read_remote(lambda: image_result(results[0]), stopping, progress)
                break
            status = task.get('status')
            if status not in ('running', 'pending', 'queued', 'processing') or not task_id:
                if status in ('failed', 'violation', 'cancelled'):
                    checkpoint('')
                raise ValueError(
                    '图片服务未生成译图 · '
                    + {
                        'failed': '远端生成失败',
                        'violation': '服务审核未通过',
                        'cancelled': '服务已取消',
                    }.get(status, '无法识别返回状态，请核对图片协议')
                )
            stage = '远端排队' if status in ('pending', 'queued') else '远端生成中'
            percent = task.get('progress')
            if isinstance(percent, (int, float)) and 0 <= percent <= 100:
                stage += f' · 服务报告 {percent:g}%'
            progress(f'{stage} · 第 {poll + 1} 次查询')
            if stopping():
                raise InterruptedError('图片任务已暂停')
            time.sleep(2)
            task = read_remote(
                lambda: request(url + '/result?id=' + quote(task_id, safe=''), key=key), stopping, progress
            )
        else:
            raise ValueError('图片仍在生成，重试可续查已保存的任务')
        with Image.open(BytesIO(data)) as result:
            if result.width != result.height or result.width * result.height > 40_000_000:
                raise image_matte.ImageQualityError('图片服务返回的画幅与参考图不一致')
            restored = result.convert('RGBA').resize((side, side), Image.Resampling.LANCZOS)
            cropped = restored.crop((left, top, left + size[0], top + size[1])).resize(
                image.size, Image.Resampling.LANCZOS
            )
            output = BytesIO()
            cropped.save(output, 'PNG')
            data = output.getvalue()
    else:
        source = BytesIO()
        image.save(source, 'PNG')
        boundary = uuid.uuid4().hex
        parts = []
        fields = [('model', settings['model']), ('prompt', prompt)]
        if side := settings.get('canvasSize'):
            fields.append(('size', f'{side}x{side}'))
        for field, value in fields:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode()
            )
        parts.extend(
            [
                f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="source.png"\r\nContent-Type: image/png\r\n\r\n'.encode(),
                source.getvalue(),
                f'\r\n--{boundary}--\r\n'.encode(),
            ]
        )
        endpoint = url if url.endswith('/images/edits') else url + '/images/edits'
        progress('已发送图片编辑请求，等待模型返回译图')
        result = request(endpoint, b''.join(parts), key, 'multipart/form-data; boundary=' + boundary)
        try:
            item = result['data'][0]
        except (TypeError, KeyError, IndexError):
            raise ValueError('接口响应中缺少 Images Edits 的 data 图片结果，请核对协议和模型') from None
        data = read_remote(lambda: image_result(item), stopping, progress)
    return data
