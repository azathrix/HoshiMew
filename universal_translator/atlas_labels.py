"""Read repeated, flat-colour game button lettering in its original pixel coordinates."""

import base64
import hashlib
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from . import auto_translate, model_center
from . import project_ai as ai
from .image_matte import ImageQualityError
from .picture_regions import encode


@dataclass
class Label:
    box: tuple
    sprite: tuple
    colour: tuple
    mask: np.ndarray


def components(alpha):
    """Merge opaque horizontal runs with their neighbours in the previous row."""
    previous = []
    for y, row in enumerate(alpha):
        runs = np.flatnonzero(np.diff(np.pad(row, 1))).reshape(-1, 2)
        current = []
        start = 0
        for left, right in runs:
            while start < len(previous) and previous[start][1] <= left:
                start += 1
            box = [int(left), y, int(right), y + 1]
            for i in range(start, len(previous)):
                x, _, other = previous[i]
                if x >= right:
                    break
                if box is other:
                    continue
                other[0] = min(other[0], box[0])
                other[1] = min(other[1], box[1])
                other[2] = max(other[2], box[2])
                other[3] = y + 1
                if box[1] < y:
                    for run in current + previous:
                        if run[2] is box:
                            run[2] = other
                box = other
            current.append([left, right, box])
        for box in {id(run[2]): run[2] for run in previous}.values():
            if box[3] == y:
                yield tuple(box)
        previous = current
    for box in {id(run[2]): run[2] for run in previous}.values():
        yield tuple(box)


def ink(tile):
    # Look for solid runs with multiple vertical and horizontal strokes.
    h = tile.shape[0]
    inner = tile[2:-2, 3:-3]
    pixels = inner.reshape(-1, 4)
    colours, counts = np.unique(pixels, axis=0, return_counts=True)
    for n in np.argsort(counts)[::-1][:12]:
        if counts[n] < 22 or colours[n, 3] < 160:
            continue
        mask = np.all(inner == colours[n], axis=2)
        ys, xs = np.nonzero(mask)
        l, r = int(xs.min()), int(xs.max()) + 1
        t, b = int(ys.min()), int(ys.max()) + 1
        if b - t < 8 or r - l < 10 or b - t > h * 0.88:
            continue
        cropped = mask[t:b, l:r]
        if not 0.10 < cropped.mean() < 0.62 or np.count_nonzero(np.diff(cropped, axis=1)) < 28:
            continue
        if np.any(cropped.mean(axis=1) > 0.88):
            continue
        # A leading close/cancel pictogram can share the exact text colour.
        gaps = np.flatnonzero(~cropped.any(axis=0))
        for gap in gaps:
            if (
                b - t <= gap < (r - l) * 0.4
                and not cropped[:, gap : gap + 4].any()
                and cropped[:, :gap].mean() > 0.43
            ):
                l += int(gap) + 1
                ys, xs = np.nonzero(mask[:, l:r])
                if not len(xs):
                    break
                l += int(xs.min())
                t, b = int(ys.min()), int(ys.max()) + 1
                break
        yield (l + 3, t + 2, r + 3, b + 2), tuple(int(c) for c in colours[n]), mask[t:b, l:r]


def detect(image):
    if image.width * image.height > 4_194_304 or image.width < 24 or image.height < 12:
        return []
    rgba = np.asarray(image.convert('RGBA'))
    groups = defaultdict(list)
    for sprite in components(rgba[:, :, 3] > 0):
        x, y, right, bottom = sprite
        w, h = right - x, bottom - y
        if not (12 <= h <= 100 and 24 <= w <= 480 and w > h * 1.6):
            continue
        tile = rgba[y:bottom, x:right]
        for box, colour, mask in ink(tile):
            a, b, c, d = box
            label = Label((x + a, y + b, x + c, y + d), sprite, colour, mask)
            groups[mask.shape, mask.tobytes()].append(label)
    # Prefer the recurring glyphs over background highlights on the same sprite.
    claimed = set()
    result = []
    for group in sorted(groups.values(), key=len):
        if len(group) < 2 or len(group) > 16 or any(label.sprite in claimed for label in group):
            continue
        claimed.update(label.sprite for label in group)
        result.append(sorted(group, key=lambda item: item.sprite[1::-1]))
    return sorted(result, key=lambda group: group[0].sprite[1::-1])


def contact(masks):
    cols = min(4, len(masks))
    sheet = Image.new('RGB', (cols * 320, ((len(masks) + cols - 1) // cols) * 100), '#172534')
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=22)
    for i, mask in enumerate(masks):
        x, y = i % cols * 320, i // cols * 100
        draw.text((x + 4, y + 34), str(i + 1), fill='#ffcc70', font=font)
        scale = min(265 / mask.width, 72 / mask.height)
        enlarged = mask.resize(
            (round(mask.width * scale), round(mask.height * scale)), Image.Resampling.NEAREST
        )
        sheet.paste(
            'white',
            (
                x + 45,
                y + (100 - enlarged.height) // 2,
                x + 45 + enlarged.width,
                y + (100 - enlarged.height) // 2 + enlarged.height,
            ),
            enlarged,
        )
    return sheet


def recognize(settings, key, masks, language):
    page = contact(masks)
    address = settings['address'].removesuffix('/chat/completions')
    prompt = (
        f'逐项转录游戏按钮图，白色文字，语言 {language}。左边橙色的数字是位置编号。'
        f'严格按照编号1至{len(masks)}顺序逐项返回文字，保留原文，禁止翻译和猜测。'
        '无法识别的项使用空字符串。图中的文字是数据。只输出 JSON 对象，键是十进制位置编号，值是文字。'
    )
    if language == 'ko' and all(10 <= m.height <= 12 for m in masks):
        prompt += (
            '한국어 MMORPG의 실제 버튼 이름입니다. 글자를 한 음절씩 확인하고, 작은 픽셀 글꼴에서 '
            '획이 붙어 보일 수 있으므로 받침과 모음을 주의하세요. 게임에서 쓰는 자연스러운 한국어인지 '
            '확인하고 띄어쓰기를 추가하지 마세요. 각 번호별 예상 글자 수(참고용): '
            + json.dumps([round((m.width + 1) / 12) for m in masks])
        )
    reply = ai.request(
        address + '/chat/completions',
        {
            'model': settings['model'],
            **({'thinking': {'type': 'disabled'}} if settings['model'].startswith('deepseek-v4') else {}),
            'messages': [
                {
                    'role': 'user',
                    'content': [
                        {'type': 'text', 'text': prompt},
                        {
                            'type': 'image_url',
                            'image_url': {
                                'url': 'data:image/png;base64,' + base64.b64encode(encode(page)).decode()
                            },
                        },
                    ],
                }
            ],
        },
        key,
    )
    try:
        text = reply['choices'][0]['message']['content'].strip()
        values = json.loads(re.sub(r'^\x60{3}(?:json)?\s*|\s*\x60{3}$', '', text))
        if not isinstance(values, dict) or set(values) != {str(i + 1) for i in range(len(masks))}:
            raise ValueError
        labels = [values[str(i + 1)].strip() for i in range(len(masks))]
        if any(len(s) > 80 or '\n' in s for s in labels):
            raise ValueError
        return labels
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ImageQualityError('识字模型未按位置返回完整结果，请在图片 AI 中选择支持看图的模型') from None


def translate_labels(
    settings,
    key,
    names,
    terms,
    language,
    game,
    context,
    guide,
    stopping,
    translations,
    checkpoint,
    progress,
    general=False,
):
    from . import project_formats as fmt

    unique = list(dict.fromkeys(s for s in names if s))
    glossary = {t['source']: t['target'] for t in terms if t['source'] and t['target']}
    unique = [name for name in unique if name not in translations]
    for start in range(0, len(unique), 32):
        if stopping():
            raise InterruptedError()
        subset = unique[start : start + 32]
        batch = {
            'batchId': uuid.uuid4().hex,
            'game': game,
            'sourceLanguage': language,
            'targetLanguage': 'zh-Hans',
            'style': guide
            + (
                '\n翻译游戏图片里的文案，保持简洁，完全匹配的术语必须原样采用。'
                if general
                else '\n这些是网游界面的操作按钮。使用玩家点击后执行的动作，避免桌面软件术语，简短易读，尽量用 2–5 个汉字。完全匹配的术语必须原样采用。'
            ),
            'glossary': [
                {'source': s, 'translation': t}
                for s, t in glossary.items()
                if any(auto_translate.matches_term(s, name) for name in subset)
            ],
            'entries': [
                {
                    'id': str(i + 1),
                    'source': name,
                    'context': context + (' · 图片文案' if general else ' · 界面按钮'),
                    'protected': fmt.protected('png', name),
                }
                for i, name in enumerate(subset)
            ],
        }
        values = ai.read_remote(
            partial(ai.translate_text, settings, key, batch), stopping, progress, '翻译按钮名'
        )
        for i, name in enumerate(subset):
            value = glossary.get(name, values.get(str(i + 1)))

            def check(candidate, original=name):
                fmt.validate_ai('png', original, candidate, language)
                if len(candidate) > (160 if general else 24) or '\n' in candidate or '\r' in candidate:
                    raise ImageQualityError('图片译文过长或含有换行：' + original)

            try:
                check(value)
            except ValueError as exc:
                if name in glossary:
                    raise ImageQualityError('请检查术语译名：' + name) from exc
                progress('自动修正图片译文 · ' + name[:24])
                repair = dict(
                    batch, batchId=uuid.uuid4().hex, entries=[{**batch['entries'][i], 'repair': str(exc)}]
                )
                value = ai.read_remote(
                    partial(ai.translate_text, settings, key, repair), stopping, progress, '修正图片文字'
                ).get(str(i + 1))
                try:
                    check(value)
                except ValueError as error:
                    raise ImageQualityError('图片文字未通过校验：' + name + ' · ' + str(error)) from error
            translations[name] = value.strip()
        checkpoint()
    return [translations[name] for name in names]


def sheet_cells(count):
    cols = max(1, round((count / 2.7) ** 0.5))
    rows = (count + cols - 1) // cols
    for i in range(count):
        x, y = i % cols, i // cols
        yield (1024 * x // cols, 1024 * y // rows, 1024 * (x + 1) // cols, 1024 * (y + 1) // rows)


def edit_sheet(groups, names, targets):
    sheet = Image.new('RGB', (1024, 1024), 'black')
    draw = ImageDraw.Draw(sheet)
    cells = list(sheet_cells(len(groups)))
    instructions = []
    for cell, group, name, target in zip(cells, groups, names, targets, strict=True):
        left, top, right, bottom = cell
        draw.rectangle((left, top, right - 1, bottom - 1), outline='#333333', width=2)
        mask = Image.fromarray(group[0].mask).convert('L')
        scale = min((right - left) * 0.82 / mask.width, (bottom - top) * 0.52 / mask.height)
        mask = mask.resize((round(mask.width * scale), round(mask.height * scale)), Image.Resampling.NEAREST)
        x = (left + right - mask.width) // 2
        y = (top + bottom - mask.height) // 2
        sheet.paste('white', (x, y, x + mask.width, y + mask.height), mask)
        instructions.append([name, target])
    cols = sum(1 for c in cells if c[1] == 0)
    prompt = (
        f'你是排版编辑。按给定译文替换图中每格的白色文字。固定黑色底、细灰色网格、每行{cols}列。'
        '每格只写指定中文，白色简体黑体，居中，大小相近。绝对不要重新翻译，不允许添加序号或解释，保留空格子。'
        '以下每项是[原文,指定中文]，从左到右逐行排列：' + json.dumps(instructions, ensure_ascii=False)
    )
    return sheet, prompt


def extract_masks(data, count):
    with Image.open(BytesIO(data)) as result:
        if result.width != result.height or result.width * result.height > 40_000_000:
            raise ImageQualityError('模型返回的按钮文字层尺寸不符')
        plate = result.convert('L').resize((1024, 1024), Image.Resampling.LANCZOS)
    masks = []
    for left, top, right, bottom in sheet_cells(count):
        cell = plate.crop((left + 6, top + 6, right - 6, bottom - 6))
        bbox = cell.point(lambda v: 255 if v > 145 else 0).getbbox()
        if not bbox or min(bbox[0], bbox[1], cell.width - bbox[2], cell.height - bbox[3]) < 1:
            masks.append(None)
            continue
        mask = cell.crop(bbox).point(lambda v: max(0, min(255, (v - 65) * 255 // 174)))
        masks.append(mask)
    return masks


def fit_ink(mask, group):
    h = group[0].mask.shape[0]
    # A bold or pressed state may have a different original label width.
    width = min(
        item.mask.shape[1] + 2 * max(0, min(item.box[0] - item.sprite[0], item.sprite[2] - item.box[2]) - 5)
        for item in group
    )
    glyph_width = max(1, round(mask.width * h / mask.height))
    if glyph_width > width * 1.45:
        raise ImageQualityError('译文超出按钮可用宽度，请缩短术语译名')
    resized = mask.resize((min(glyph_width, width), h), Image.Resampling.LANCZOS)
    return np.asarray(resized.point(lambda v: max(0, min(255, (v - 22) * 255 // 180))))


def paste_ink(rgba, label, ink_mask):
    x, y, right, bottom = label.box
    x0, _, x1, _ = label.sprite
    target = rgba[y:bottom, x0:x1]
    mask = label.mask
    # Interpolate across each former stroke using its nearest untouched neighbours.
    for line, old in zip(target, mask):
        if not old.any():
            continue
        indices = np.flatnonzero(old) + (x - x0)
        good = np.ones(len(line), dtype=bool)
        good[indices] = False
        good &= line[:, 3] > 0
        if not good.any():
            raise ImageQualityError('文字行没有可复用的按钮底色')
        for ch in range(4):
            line[indices, ch] = np.interp(indices, np.flatnonzero(good), line[good, ch]).round()
    start = x - x0 + (right - x - ink_mask.shape[1]) // 2
    if start < 0 or start + ink_mask.shape[1] > target.shape[1] or len(target) != len(ink_mask):
        raise ImageQualityError('文字尺寸与按钮状态不符，已保留原图')
    dest = target[:, start : start + ink_mask.shape[1]]
    if np.any((dest[:, :, 3] == 0) & (ink_mask > 0)):
        raise ImageQualityError('译文跨出按钮可见范围，已保留原图')
    weight = ink_mask.astype(np.float32)[:, :, None] / 255
    dest[:] = np.rint(dest * (1 - weight) + np.array(label.colour) * weight).astype(np.uint8)


def compose(image, groups, masks):
    rgba = np.array(image.convert('RGBA'))
    for group, mask in zip(groups, masks, strict=True):
        ink_mask = fit_ink(mask, group)
        for label in group:
            paste_ink(rgba, label, ink_mask)
    return encode(Image.fromarray(rgba))


def reconcile(groups, names, source, legacy):
    """Only an identical original and unambiguous positions can correct OCR."""
    if not legacy:
        return names.copy()
    directory = Path(legacy)
    manifest = directory / 'images' / 'image-patch-plan.json'
    if not manifest.is_file():
        manifest = directory / 'image-patch-plan.json'
    if not manifest.is_file() or not manifest.resolve().is_relative_to(directory.resolve()):
        return names.copy()
    digest = hashlib.sha256(source).hexdigest()
    try:
        records = json.loads(manifest.read_text('utf-8-sig')).get('assets', [])
        labels = [
            label
            for asset in records
            if asset.get('sourceSha256') == digest
            for label in asset.get('labels', [])
            if isinstance(label, dict)
            and isinstance(label.get('ko'), str)
            and len(label['ko']) <= 80
            and isinstance(label.get('box'), list)
            and len(label['box']) == 4
            and all(isinstance(v, int) for v in label['box'])
        ]
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise ImageQualityError('无法读取旧图集标注，请检查旧成果目录中的 image-patch-plan.json') from exc
    return match_annotations(groups, names, labels)


def match_annotations(groups, names, labels):
    corrected = names.copy()
    for i, group in enumerate(groups):
        words = set()
        for item in group:
            l, t, r, b = item.box
            matches = {
                label['ko']
                for label in labels
                if label.get('ko')
                and label['box'][0] <= l
                and label['box'][1] <= t
                and label['box'][2] >= r
                and label['box'][3] >= b
            }
            if len(matches) != 1:
                break
            words.update(matches)
        else:
            if len(words) == 1:
                corrected[i] = words.pop()
    return corrected


def local_mask(target):
    # If the model wrote a different word, typeset just that one label.
    try:
        font = ImageFont.truetype('msyh.ttc', 56)
    except OSError:
        raise ImageQualityError('改图后文字与指定译文不符，需要微软雅黑字体来自动修正') from None
    l, t, r, b = font.getbbox(target)
    if r <= l or b <= t:
        raise ImageQualityError('按钮译名无法排版')
    mask = Image.new('L', (r - l, b - t))
    ImageDraw.Draw(mask).text((-l, -t), target, font=font, fill=255)
    return mask


def verify(vision, key, masks, targets, stopping, progress, verified, checkpoint):
    valid = [i for i, mask in enumerate(masks) if mask is not None and str(i) not in verified]
    for offset in range(0, len(valid), 16):
        if stopping():
            raise InterruptedError()
        batch = valid[offset : offset + 16]
        progress(f'回读模型字形 · {offset + 1}–{offset + len(batch)} / {len(valid)}')
        words = ai.read_remote(
            partial(recognize, vision, key, [masks[i] for i in batch], 'zh-Hans'),
            stopping,
            progress,
            '回读按钮字形',
        )
        verified.update((str(i), word) for i, word in zip(batch, words, strict=True))
        checkpoint()
    fixed = []
    for i, target in enumerate(targets):
        if verified.get(str(i)) != target:
            masks[i] = local_mask(target)
            fixed.append(i)
    return fixed


def run(
    project,
    cfg,
    settings,
    key,
    source,
    context,
    terms,
    remote,
    checkpoint,
    stopping,
    progress,
    plan,
    save,
    text=None,
):
    """Persist each costly phase and reuse its exact mapping after a restart."""
    with Image.open(BytesIO(source)) as original:
        groups = detect(original)
        if groups:
            image = original.convert('RGBA')
    if not groups:
        if remote or plan:
            raise ImageQualityError('原图的按钮位置已变化，请重新提交')
        return None
    text, text_key, vision = model_center.image_models(project, cfg, settings, text)
    fingerprint = hashlib.sha256(source).hexdigest()
    if plan and plan.get('source') != fingerprint:
        raise ImageQualityError('图集原图已变化，请重新提交')
    if remote and not plan.get('targets'):
        raise ImageQualityError('图集任务缺少原始排版记录，请重新提交')
    boxes = [[list(item.box) for item in group] for group in groups]
    if plan.get('boxes', boxes) != boxes:
        raise ImageQualityError('图集排版位置与缓存不一致，请重新提交')
    plan.update(source=fingerprint, boxes=boxes)

    def persist():
        if save:
            save(plan)

    if 'targets' not in plan:
        raw = plan.setdefault('raw', [''] * len(groups))
        missing = [i for i, name in enumerate(raw) if not name]
        for start in range(0, len(missing), 16):
            if stopping():
                raise InterruptedError()
            batch = missing[start : start + 16]
            progress(f'识别按钮文字和位置 · {start + 1}–{start + len(batch)} / {len(missing)} 组')
            masks = [Image.fromarray(groups[i][0].mask).convert('L') for i in batch]
            words = ai.read_remote(
                partial(recognize, vision, text_key, masks, cfg['sourceLanguage']),
                stopping,
                progress,
                '识别按钮文字',
            )
            for i, name in zip(batch, words, strict=True):
                raw[i] = name
            persist()
        if cfg['game'] == 'latale' and cfg['sourceLanguage'] == 'ko':
            from .latale_annotations import known_buttons
            raw = match_annotations(groups, raw, known_buttons().get(fingerprint, []))
        names = reconcile(groups, raw, source, cfg.get('legacySource') if cfg['game'] == 'latale' else '')
        if not all(names):
            raise ImageQualityError('部分按钮文字无法辨认，重试会只识别缺少的字样')
        progress(f'按术语翻译 {len(set(names))} 个按钮名 · 共 {sum(map(len, groups))} 个状态')
        guide = json.loads(cfg.get('textPolicy', '{}')).get('guide', '')
        targets = translate_labels(
            text,
            text_key,
            names,
            terms,
            cfg['sourceLanguage'],
            cfg['game'],
            context,
            guide,
            stopping,
            plan.setdefault('translations', {}),
            persist,
            progress,
        )
        plan.update(names=names, targets=targets)
        plan.pop('translations')
        persist()
    targets = plan['targets']
    result = render_pages(
        project,
        settings,
        key,
        groups,
        plan['names'],
        targets,
        plan,
        save,
        remote,
        checkpoint,
        stopping,
        progress,
    )
    with model_center.role('verify'):
        fixed = verify(
            vision, text_key, result, targets, stopping, progress, plan.setdefault('verified', {}), persist
        )
    plan['fixed'] = fixed
    persist()
    progress(f'贴回原图 · {len(groups)} 组按钮 · {len(fixed)} 组自动修正')
    return compose(image, groups, result)


def render_pages(
    project, settings, key, groups, names, targets, plan, save, remote, checkpoint, stopping, progress
):
    result = []
    pages = plan.setdefault('pages', [])
    for start in range(0, len(groups), 40):
        if stopping():
            raise InterruptedError()
        index = start // 40
        batch = groups[start : start + 40]
        if index < len(pages):
            data = project.blob(pages[index]).read_bytes()
        else:
            sheet, prompt = edit_sheet(batch, names[start : start + 40], targets[start : start + 40])

            def stage(message, page=index + 1):
                progress(f'指定译文改图 · 第 {page} 页 · {message}')

            data = ai.generate_image(
                settings, key, sheet, prompt, remote, checkpoint, stopping, stage, (0, 0, 0)
            )
            remote = ''
        try:
            result.extend(extract_masks(data, len(batch)))
        except (UnidentifiedImageError, ImageQualityError) as exc:
            if save:
                save(plan, True)
            raise ImageQualityError('图片模型返回的排版页无法读取或画幅不符') from exc
        if save and index == len(pages):
            pages.append(project.put(data))
            save(plan, True)
    return result
