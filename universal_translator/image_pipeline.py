"""Image task stages. Checkpoints belong to a job. Verified results belong to the project."""

import hashlib
import json
import unicodedata
from collections import Counter
from io import BytesIO
from pathlib import Path

from PIL import Image

from . import atlas_labels as atlas
from . import auto_translate, button_states, model_center
from .latale_annotations import known_buttons
from . import project_ai as ai
from . import project_formats as fmt
from .image_entries import fingerprint, get_cache, lookup_many, remember
from .image_matte import ImageQualityError
from .image_recognition import KINDS, inspect_image, remove_stroke_tails
from .picture_regions import encode


def enabled(cfg, settings):
    text = json.loads(cfg.get('text', '{}'))
    visual = model_center.policy(cfg)['roles'].get('vision')
    return settings.get(
        'smart', bool((visual or text.get('address')) and text.get('model') and not settings.get('atlas'))
    )


def relevant(names, terms):
    return sorted(
        (t['source'], t['target'])
        for t in terms
        if any(auto_translate.matches_term(t['source'], name) for name in names)
    )


def read_glyphs(groups, plan, vision, key, language, stopping, progress, persist):
    raw = plan.setdefault('raw', [''] * len(groups))
    todo = [i for i, name in enumerate(raw) if not name]
    for start in range(0, len(todo), 16):
        batch = todo[start : start + 16]
        progress(f'识别按钮文字 · {start + 1}–{start + len(batch)} / {len(todo)} 组')
        masks = [Image.fromarray(groups[i][0].mask).convert('L') for i in batch]

        def read(masks=masks):
            return atlas.recognize(vision, key, masks, language)

        values = ai.read_remote(read, stopping, progress, '识别图集')
        for i, value in zip(batch, values, strict=True):
            raw[i] = value
        persist()
    return raw


def render_atlas(
    project,
    settings,
    key,
    vision,
    text_key,
    image,
    groups,
    plan,
    save,
    remote,
    checkpoint,
    stopping,
    progress,
    persist,
    custom,
):
    names, targets = plan['names'], plan['targets']
    blobs = plan.setdefault('glyphs', [''] * len(groups))
    masks = [None] * len(groups)
    for i, blob in enumerate(blobs):
        if blob:
            with Image.open(project.blob(blob)) as cached:
                masks[i] = cached.convert('L')
        elif names[i] in custom:
            masks[i] = atlas.local_mask(targets[i])
            plan.setdefault('verified', {})[str(i)] = targets[i]
    todo = [i for i, m in enumerate(masks) if m is None]
    if todo:
        generated = atlas.render_pages(
            project,
            settings,
            key,
            [groups[i] for i in todo],
            [names[i] for i in todo],
            [targets[i] for i in todo],
            plan,
            save,
            remote,
            checkpoint,
            stopping,
            progress,
        )
        for i, mask in zip(todo, generated, strict=True):
            masks[i] = mask
    verified = plan.setdefault('verified', {})
    # Verify at the actual size and stroke weight used on the button.
    final = []
    for i, mask in enumerate(masks):
        if mask is None:
            final.append(None)
            continue
        try:
            final.append(Image.fromarray(atlas.fit_ink(mask, groups[i])))
        except ImageQualityError:
            final.append(None)
    with model_center.role('verify'):
        fixed = atlas.verify(vision, text_key, final, targets, stopping, progress, verified, persist)
    for i in fixed:
        masks[i] = final[i]
    progress(f'检查字形和透明间隔 · {len(groups)} 组 · 修正 {len(fixed)} 组')
    output = atlas.compose(image, groups, masks)
    if save:
        plan['glyphs'] = [project.put(encode(mask)) for mask in masks]
    local = sum(1 for i, name in enumerate(names) if name in custom and not blobs[i])
    reads = len(groups) - len(fixed) - local - sum(bool(b) for b in blobs)
    summary = [f'字形回读 {reads} 组'] if reads else []
    if plan.get('annotated'):
        summary.insert(0, f"核对原文标注 {plan['annotated']} 组")
    if any(blobs):
        summary.append(f'复用 {sum(bool(b) for b in blobs)} 组')
    if local:
        summary.append(f'本地排版 {local} 组')
    if fixed:
        summary.append(f'修正 {len(fixed)} 组')
    if plan.get('layout') == 'states':
        summary.append('仅替换按钮文字，保留图标')
    plan.update(fixed=fixed, quality=' · '.join(summary))
    return output


def normalized_counts(names, boxes):
    result = Counter()
    for name, positions in zip(names, boxes, strict=True):
        # Separate UI pictograms are sometimes appended to a word during OCR.
        # Do not drop attached characters, punctuation, operators or shortcut keys.
        words = name.split()
        if len(words) > 1 and len(words[-1]) == 1 and unicodedata.category(words[-1]) == 'So':
            words.pop()
        result[''.join(words).casefold()] += len(positions)
    return result


def misplaced(plan, actual, boxes, size):
    """Match each OCR result once, allowing for imprecise coordinates and changing label widths."""
    candidates={}
    for word,positions in zip(actual,boxes,strict=True):
        normalized=next(iter(normalized_counts([word],[positions])))
        candidates.setdefault(normalized,[]).extend(positions)
    errors=[]
    for word,positions in zip(plan['targets'],plan['boxes'],strict=True):
        normalized=next(iter(normalized_counts([word],[positions])))
        options=candidates.get(normalized,[])
        for left,top,right,bottom in positions:
            def distance(rect):
                x,y,r,b=rect
                dx=abs(x+r-left-right)/2
                dy=abs(y+b-top-bottom)/2
                return max(dx/max(5,size[0]*0.06,(right-left)*0.55),dy/max(5,size[1]*0.055,(bottom-top)*0.7))
            closest=min(options,key=distance,default=None)
            if closest is None or distance(closest)>1:
                errors.append(word)
            else:
                options.remove(closest)
    return errors


def render_scene(
    project,
    settings,
    key,
    source,
    context,
    vision,
    text_key,
    plan,
    save,
    remote,
    checkpoint,
    stopping,
    progress,
):
    with Image.open(BytesIO(source)) as original:
        size=original.size
    assignments = [
        {'原文': n, '指定译文': t, '应出现次数': len(boxes),'原图参考框':boxes}
        for n, t, boxes in zip(plan['names'], plan['targets'], plan['boxes'], strict=True)
    ]
    expected = normalized_counts(plan['targets'], plan['boxes'])
    for attempt in range(plan.get('attempt', 0), 2):
        if stopping():
            raise InterruptedError()
        if plan.get('candidate'):
            output = project.blob(plan['candidate']).read_bytes()
        else:
            progress('按指定译文修复图片' if attempt else '按指定译文改图')
            assigned = {'替换表': assignments,'原图尺寸':size,'参考框':'原图像素左上右下，位置近似，逐个原位替换，不交换按钮。'}
            if attempt:
                assigned['上次成图漏掉或写错的译名'] = plan.get('missing', [])
            output = ai.translate_image(
                settings, key, source, context, [], remote, checkpoint, stopping, progress, assigned=assigned
            )
            if plan['kind'] in ('ui', 'buttons', 'atlas'):
                output, plan['cleaned'] = remove_stroke_tails(source, output)
            if plan.get('editBounds'):
                # A retry may redraw the entire scene. Keep only the original OCR regions.
                with Image.open(BytesIO(source)) as src, Image.open(BytesIO(output)) as drawn:
                    clipped = src.convert('RGBA')
                    for rect in plan['editBounds']:
                        clipped.paste(drawn.crop(rect).convert('RGBA'), tuple(rect))
                    output = encode(clipped)
            remote = ''
            if save:
                plan['candidate'] = project.put(output)
                save(plan, True)
        progress('回读成图 · 核对译名与出现次数')
        with model_center.role('verify'):
            _, actual, boxes = inspect_image(vision, text_key, output, 'zh-Hans', stopping, progress)
        counts = normalized_counts(actual, boxes)
        drift=misplaced(plan,actual,boxes,size) if counts==expected and plan['kind'] in ('buttons','ui','atlas') else []
        if counts == expected and not drift:
            plan['quality'] = '成图回读通过' if not attempt else '自动修复后回读通过'
            if plan.get('sheetCount') and not attempt:
                plan['quality'] += f" · {plan['sheetCount']} 张拼图回贴"
            if plan.get('cleaned'):
                plan['quality'] += f' · 清理 {plan["cleaned"]} 个残留像素'
            return output
        plan['missing'] = drift or list((expected - counts).elements())
        plan.pop('candidate', None)
        plan['attempt'] = attempt + 1 if attempt == 0 else 0
        if save:
            save(plan, True)
        if not attempt:
            progress('成图未通过校验 · 自动修复 1/1')
    missing = '、'.join(dict.fromkeys(plan['missing']))[:90]
    raise ImageQualityError(
        '成图回读与指定文字、位置或数量不符，已拦截异常译图。'
        + ('请核对 ' + missing if missing else '发现额外文字')
    )


def recognize_scene(project, vision, key, source, language, stopping, progress, refresh=False, save=True):
    identity = fingerprint('screen-v1', vision, fmt.digest(source), language)
    cached = get_cache(project, identity) if save and not refresh else None
    if cached:
        progress('复用 OCR 文字与位置')
        return cached
    progress('OCR · 检查可翻译文字')
    result = inspect_image(vision, key, source, language, stopping, progress)
    if result[0] == 'none':
        with Image.open(BytesIO(source)) as image:
            visible = image.convert('RGBA').getchannel('A').getbbox()
        if visible:
            progress('切换背景复核无文字图片')
            result = inspect_image(vision, key, source, language, stopping, progress, light=True)
    if save:
        with project.db() as db:
            remember(db, identity, result)
    return result


def screen(project, cfg, settings, row, stopping, progress, force):
    options = model_center.policy(cfg)
    profile = options['roles'].get('vision') or json.loads(cfg.get('text', '{}'))
    if not profile.get('address') or not profile.get('model'):
        raise ValueError('请在 AI 中心为文字识别选择支持看图的模型')
    vision = dict(address=profile['address'], model=profile['model'])
    if not options['roles'].get('vision') and settings.get('visionModel'):
        vision['model'] = settings['visionModel']
    if options['prompts'].get('vision'):
        vision['instruction'] = options['prompts']['vision']
    key = project.credentials.get('text', vision['address'])
    source = project.blob(row['source']).read_bytes()
    kind, names, boxes = recognize_scene(project, vision, key, source, cfg['sourceLanguage'], stopping,
                                         progress, refresh=force)
    note = f'OCR · 发现 {len(names)} 条文字，待翻译' if names else 'OCR · 无可译文字，跳过绘图'
    return dict(kind=kind, names=names, boxes=boxes, count=len(names), source=row['source'], quality=note)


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
    custom=None,
    force=False,
    text=None,
    prepare_only=False,
):
    custom = custom or {}
    language = cfg['sourceLanguage']
    options = model_center.policy(cfg)
    text, text_key, vision = model_center.image_models(project, cfg, settings, text)
    guide = json.loads(cfg.get('textPolicy', '{}')).get('guide', '')
    profile = fingerprint(
        'image-v1',
        cfg['game'],
        language,
        vision,
        text['model'],
        guide,
        settings.get('model'),
        settings.get('address'),
        settings.get('protocol'),
    )
    # Changes to pricing, names or terminology extraction must not invalidate paid drawings.
    prompts = {
        key: value
        for key, value in options['prompts'].items()
        if key in ('vision', 'text', 'image', 'verify', 'proof')
    }
    if 'vision' in prompts:
        vision = dict(vision, instruction=prompts['vision'])
    checks = {
        role: (item['engine'], item['address'], item['model'])
        for role, item in options['roles'].items()
        if role in ('proof', 'verify')
    }
    if 'proof' not in checks:
        prompts.pop('proof', None)
    if prompts or checks:
        profile = fingerprint(profile, prompts, checks)
    digest = hashlib.sha256(source).hexdigest()
    cache_key = fingerprint(profile, digest)
    if plan.get('cached') and plan.get('source') == digest and plan.get('profile') == profile:
        return source if plan['kind'] == 'none' else project.blob(plan['output']).read_bytes()
    if plan and (plan.get('source') != digest or plan.get('profile') != profile):
        raise ImageQualityError('源图或模型方案有变，请重新提交此条目')
    if remote and not plan.get('targets'):
        raise ImageQualityError('远端任务缺少原始排版记录')

    def persist():
        if save:
            save(plan)

    progress('检查原图指纹与翻译缓存')
    cached = get_cache(project, cache_key) if save and not force and not plan else None
    if cached:
        valid = cached['termHash'] == fingerprint(relevant(cached['names'], terms))
        valid = valid and all(
            custom.get(s, t) == t for s, t in zip(cached['names'], cached['targets'], strict=True)
        )
        if not set(custom).issubset(cached['names']):
            valid = False
        if valid and (cached['kind'] == 'none' or project.blob(cached['output']).is_file()):
            output = source if cached['kind'] == 'none' else project.blob(cached['output']).read_bytes()
            if cached['kind'] == 'none' or fmt.digest(output) == cached['output']:
                plan.update(cached, cached=True)
                persist()
                progress('复用已验证的图片结果')
                return output
    plan.update(profile=profile, source=digest, cacheKey=cache_key, smart=True, personal=bool(custom))
    with Image.open(BytesIO(source)) as original:
        if original.width * original.height > 40_000_000:
            raise ImageQualityError('图像过大，已保留原图')
        image = original.convert('RGBA')
    groups = atlas.detect(image)
    regular = len(groups) >= 2 and all(len(g) == 4 for g in groups)
    if 'layout' not in plan and cached:
        for k in ('raw', 'kind', 'names', 'boxes', 'layout'):
            plan[k] = cached[k]
    latale = cfg['game'] == 'latale' and language == 'ko'
    # Never reinterpret a pending provider request or discard a paid candidate.
    if plan.get('layout') == 'states':
        groups = button_states.mixed(image)
    elif (
        latale
        and not regular
        and not custom
        and not remote
        and not plan.get('candidate')
        and ('layout' not in plan or (plan.get('layout') == 'scene' and 'missing' in plan))
        and 'BUTTON' in Path(context).stem.upper()
    ):
        states = button_states.mixed(image)
        if states:
            groups = states
            for field in ('names', 'raw', 'boxes', 'targets', 'lockedTerms', 'attempt', 'missing', 'cleaned'):
                plan.pop(field, None)
            plan['layout'] = 'states'
    plan.setdefault('layout', 'atlas' if regular else 'scene')
    atlas_mode = plan['layout'] in ('atlas', 'states')
    glyph_keys = []
    if prepare_only and atlas_mode:
        return None
    if atlas_mode:
        boxes = [[list(label.box) for label in group] for group in groups]
        if plan.get('boxes', boxes) != boxes:
            raise ImageQualityError('按钮坐标与缓存不一致，请重新提交')
        plan.update(boxes=boxes, kind='buttons')
        if not plan.get('raw'):
            ids = [
                fingerprint('ocr', vision, language, g[0].mask.shape, fmt.digest(g[0].mask.tobytes()))
                for g in groups
            ]
            found = lookup_many(project, ids) if save and not force else {}
            plan['raw'] = [found.get(k, '') for k in ids]
        if latale and 'targets' not in plan and not custom:
            hints = known_buttons().get(digest)
            if hints:
                verified = atlas.match_annotations(groups, [''] * len(groups), hints)
                plan['raw'] = [ref or word for ref, word in zip(verified, plan['raw'], strict=True)]
                plan['annotated'] = sum(map(bool, verified))
                progress(f'核对同版按钮标注 · {plan["annotated"]} 组')
        if 'targets' in plan:
            names = plan['names']
        else:
            raw = read_glyphs(groups, plan, vision, text_key, language, stopping, progress, persist)
            if not all(raw) and not stopping():
                progress('单独复核未识别的小字')
                raw = read_glyphs(groups, plan, vision, text_key, language, stopping, progress, persist)
            names = atlas.reconcile(
                groups, raw, source, cfg.get('legacySource') if cfg['game'] == 'latale' else ''
            )
        if not all(names):
            raise ImageQualityError('存在无法辨认的按钮，重试仅补识别缺少的文字')
        plan['names'] = names
    elif 'names' not in plan:
        kind, names, boxes = recognize_scene(project, vision, text_key, source, language, stopping, progress,
                                              refresh=force, save=bool(save))
        plan.update(kind=kind, names=names, raw=names, boxes=boxes)
        persist()
    names = plan['names']
    plan['count'] = len(set(names))
    plan['termHash'] = fingerprint(relevant(names, terms))
    if custom and not set(custom).issubset(names):
        raise ImageQualityError('本次识别未能定位已编辑的图片文字，已保留修改')
    if plan['kind'] == 'none':
        plan.update(targets=[], quality='未发现可译文字 · 跳过图片生成')
        persist()
        return source
    if 'targets' in plan and plan.get('lockedTerms') and plan['lockedTerms'] != plan['termHash']:
        raise ImageQualityError('本任务涉及的术语已更改，请重新提交该图片')
    word_keys = {n: fingerprint('word', profile, n, relevant([n], terms)) for n in set(names)}
    if 'targets' not in plan:
        plan['lockedTerms'] = plan['termHash']
        progress(f'{KINDS[plan["kind"]]} · 术语匹配与翻译 · {len(set(names))} 条')
        translations = plan.setdefault('translations', {})
        glossary = dict(relevant(names, terms))
        found = lookup_many(project, word_keys.values()) if save and not force else {}
        for name in names:
            value = custom.get(name) or glossary.get(name) or found.get(word_keys[name])
            if value:
                fmt.validate('png', name, value)
                translations[name] = value
        plan['reused'] = len(translations)
        hints = relevant(names, settings.get('suggestions', []))
        if hints:
            guide += '\n本次候选术语，供参考：' + json.dumps(hints, ensure_ascii=False)
        plan['targets'] = atlas.translate_labels(
            text,
            text_key,
            names,
            terms,
            language,
            cfg['game'],
            context,
            guide,
            stopping,
            translations,
            persist,
            progress,
            general=not atlas_mode,
        )
        plan.pop('translations')
        persist()
    targets = plan['targets']
    if prepare_only:
        return None
    if atlas_mode:
        for name, target in zip(names, targets, strict=True):
            glyph_keys.append(fingerprint('glyph', profile, name, target))
        if 'glyphs' not in plan:
            plan['glyphs'] = []
            found = lookup_many(project, glyph_keys) if save and not force else {}
            for k in glyph_keys:
                blob = found.get(k)
                plan['glyphs'].append(blob if blob and project.blob(blob).is_file() else '')
            plan['verified'] = {str(i): targets[i] for i, b in enumerate(plan['glyphs']) if b}
            persist()
        output = render_atlas(
            project,
            settings,
            key,
            vision,
            text_key,
            image,
            groups,
            plan,
            save,
            remote,
            checkpoint,
            stopping,
            progress,
            persist,
            custom,
        )
    else:
        output = render_scene(
            project,
            settings,
            key,
            source,
            context,
            vision,
            text_key,
            plan,
            save,
            remote,
            checkpoint,
            stopping,
            progress,
        )
    if save:
        plan['output'] = project.put(output)
        persist()
        plan['memory'] = {}
        for i, (name, target) in enumerate(zip(names, targets, strict=True)):
            if name not in custom:
                plan['memory'][word_keys[name]] = target
            if atlas_mode:
                mask = groups[i][0].mask
                plan['memory'][
                    fingerprint('ocr', vision, language, mask.shape, fmt.digest(mask.tobytes()))
                ] = name
                plan['memory'][glyph_keys[i]] = plan['glyphs'][i]
    return output


def recompose_buttons(project, row, source, progress):
    """Re-edit a previously translated atlas even after the model profile changed."""
    with project.db() as db:
        old = db.execute(
            """SELECT aw.data FROM atlas_work aw JOIN work w ON w.job=aw.job AND w.entry=aw.entry
            WHERE aw.entry=? AND w.state='done' AND json_extract(aw.data,'$.output')=?
            ORDER BY aw.job DESC LIMIT 1""",
            (row['id'], row['previous']),
        ).fetchone()
        if not old:
            return None
        prev = json.loads(old[0])
        if (
            prev.get('layout') not in ('atlas','states')
            or not prev.get('glyphs')
            or prev.get('source') != fmt.digest(source)
        ):
            return None
        labels = dict(
            db.execute(
                """SELECT e.source,e.target FROM image_labels i
                   JOIN entries e ON i.entry=e.id WHERE i.parent=? AND e.active=1""",
                (row['id'],),
            )
        )
    progress('核对原图和按钮坐标')
    with Image.open(BytesIO(source)) as original:
        image = original.convert('RGBA')
    groups = button_states.mixed(image) if prev['layout']=='states' else atlas.detect(image)
    boxes = [[list(label.box) for label in group] for group in groups]
    if not boxes or boxes != prev['boxes'] or set(prev['names']) != set(labels):
        raise ImageQualityError('已保存的按钮位置或文字与原图不匹配，已保留上版译图')
    targets = [labels[name] for name in prev['names']]
    masks = []
    glyphs = []
    reused = 0
    for new, old, blob in zip(targets, prev['targets'], prev['glyphs'], strict=True):
        if old == new and blob and project.blob(blob).is_file():
            raw = project.blob(blob).read_bytes()
            if fmt.digest(raw) != blob:
                raise ImageQualityError('旧字形校验失败，已保留上版译图')
            with Image.open(BytesIO(raw)) as cached:
                mask = cached.convert('L')
            reused += 1
        else:
            mask = atlas.local_mask(new)
            blob = project.put(encode(mask))
        masks.append(mask)
        glyphs.append(blob)
    progress('合成按钮并校验透明间隔')
    output = atlas.compose(image, groups, masks)
    plan = {k: prev[k] for k in ('layout', 'source', 'names', 'raw', 'boxes', 'kind')}
    plan.update(
        smart=True,
        personal=True,
        glyphs=glyphs,
        targets=targets,
        output=project.put(output),
        count=len(labels),
        reused=reused,
        quality=f'复用 {reused} 组 · 本地排版 {len(groups) - reused} 组',
    )
    return output, plan


def commit(db, plan):
    if not plan.get('cacheKey') or plan.get('cached'):
        return
    memory = plan.pop('memory', {})
    for key, value in memory.items():
        remember(db, key, value)
    if not plan.get('personal'):
        remember(db, plan['cacheKey'], plan)
