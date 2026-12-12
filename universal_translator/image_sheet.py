"""Pack OCR rectangles across pending images, then verify each recomposed original separately."""

import json
from io import BytesIO

from PIL import Image

from . import image_entries, image_pipeline, project_ai as ai
from .image_matte import ImageQualityError
from .picture_regions import encode


def rectangles(plan, size):
    # Merge overlapping padded boxes so that a later paste cannot undo an earlier edit.
    width, height = size
    regions = []
    for name, target, boxes in zip(plan['names'], plan['targets'], plan['boxes'], strict=True):
        for l, t, r, b in boxes:
            if not (0 <= l < r <= width and 0 <= t < b <= height):
                return []
            pad = min(16, max(4, (b - t) // 4))
            x, y, end, bottom = max(0, l - pad), max(0, t - pad), min(width, r + pad), min(height, b + pad)
            labels = [(name, target, [l, t, r, b])]
            while True:
                overlap = next(
                    (
                        region
                        for region in regions
                        if region[0] < end and x < region[2] and region[1] < bottom and y < region[3]
                    ),
                    None,
                )
                if not overlap:
                    break
                regions.remove(overlap)
                a, c, d, e, old = overlap
                x, y, end, bottom = min(x, a), min(y, c), max(end, d), max(bottom, e)
                labels.extend(old)
            regions.append((x, y, end, bottom, labels))
    return sorted(regions, key=lambda box: box[1] - box[3])


def place(regions, cursor, side):
    x, y, bottom = cursor
    pieces = []
    for l, t, r, b, labels in regions:
        w, h = r - l, b - t
        if x + w + 4 > side:
            x, y = 4, bottom + 8
        if x + w + 4 > side or y + h + 4 > side:
            return None
        pieces.append(([l, t, r, b], [x, y, x + w, y + h], labels))
        bottom = max(y + h, bottom)
        x += w + 8
    return pieces, (x, y, bottom)


def store(db, jid, eid, plan):
    db.execute(
        'INSERT OR REPLACE INTO atlas_work VALUES (?,?,?)', (jid, eid, json.dumps(plan, ensure_ascii=False))
    )


def prepare(project, cfg, job, row, info, key, terms, head, checkpoint, stopping, progress):
    jid = job['id']
    side = info.get('sheetSize', 1024)
    if (
        side not in (512, 1024, 1536, 2048)
        or head.get('candidate')
        or head.get('attempt')
        or head.get('sheetDone')
    ):
        return
    sheet = head.get('sheet')
    if not sheet:
        if row['remote'] or head.get('layout') in ('atlas', 'states') or head.get('cached'):
            return
        with project.db() as db:
            rows = db.execute(
                """SELECT e.*,a.path FROM work w JOIN entries e ON e.id=w.entry
                JOIN assets a ON e.asset=a.id WHERE w.job=? AND w.state='pending' AND w.remote=''
                AND e.active AND a.active AND e.rev=w.rev AND a.reader='png' AND e.slot='image'
                AND e.id>=? ORDER BY e.id LIMIT 12""",
                (jid, row['id']),
            ).fetchall()
        if not rows or rows[0]['id'] != row['id']:
            return
        sheet = []
        cursor = (4, 4, 4)
        labels = 0
        for i, entry in enumerate(rows):
            if stopping():
                raise InterruptedError()
            eid = entry['id']
            if i:
                with project.db() as db:
                    if db.execute('SELECT 1 FROM atlas_work WHERE job=? AND entry=?', (jid, eid)).fetchone():
                        continue
            source = project.blob(entry['source']).read_bytes()
            with Image.open(BytesIO(source)) as image:
                size = image.size
            if len(rows) == 1 and max(size) <= side and not head:
                return
            plan = {} if i else head

            def save(value, complete=False):
                with project.db() as db:
                    store(db, jid, eid, value)

            try:
                result = image_pipeline.run(
                    project,
                    cfg,
                    info,
                    key,
                    source,
                    entry['path'],
                    terms,
                    '',
                    checkpoint,
                    stopping,
                    progress,
                    plan,
                    save,
                    custom=image_entries.overrides(project, eid),
                    force=bool(job['force']),
                    prepare_only=True,
                )
            except ImageQualityError:
                if not i:
                    raise
                # The affected work item will handle its own OCR failure when it reaches the queue head.
                break
            if result is not None or plan.get('layout') != 'scene' or not plan.get('targets'):
                if not i:
                    return
                continue
            regions = rectangles(plan, size)
            count = sum(len(boxes) for boxes in plan['boxes'])
            layout = place(regions, cursor, side) if regions and labels + count <= 96 else None
            if not layout:
                break
            pieces, cursor = layout
            sheet.append(dict(id=eid, source=entry['source'], rev=entry['rev'], pieces=pieces))
            labels += count
            if not i:
                single = max(size) <= side
        if not sheet or (len(sheet) == 1 and single):
            return
        head['sheet'] = sheet
        with project.db() as db:
            store(db, jid, row['id'], head)

    # Persist the exact mapping before sending a paid request. A remote ID belongs
    # to this page and must never be polled as an individual picture.
    canvas = Image.new('RGBA', (side, side))
    assigned = []
    for item in sheet:
        with Image.open(project.blob(item['source'])) as src:
            for crop, dest, labels in item['pieces']:
                canvas.paste(src.crop(crop).convert('RGBA'), tuple(dest))
                dx, dy = dest[0] - crop[0], dest[1] - crop[1]
                for name, target, (l, t, r, b) in labels:
                    assigned.append(
                        {'原文': name, '指定译文': target, '位置': [l + dx, t + dy, r + dx, b + dy]}
                    )
    progress(f'拼图翻译 · {len(sheet)} 张原图 · {len(assigned)} 处文字 · {side} × {side}')
    try:
        data = ai.translate_image(
            dict(info, canvasSize=side),
            key,
            encode(canvas),
            'OCR-SHEET.PNG',
            [],
            row['remote'],
            checkpoint,
            stopping,
            progress,
            assigned={'画布尺寸': side, '坐标': '像素左上右下', '替换表': assigned},
        )
        with Image.open(BytesIO(data)) as image:
            if image.size != (side, side):
                raise ImageQualityError('拼图尺寸不符')
            result = image.convert('RGBA')
    except ImageQualityError:
        progress('拼图未通过校验，转为单图处理')
        result = None

    candidates = {}
    if result is not None:
        for item in sheet:
            with Image.open(project.blob(item['source'])) as src:
                output = src.convert('RGBA')
            for crop, dest, _ in item['pieces']:
                tile = result.crop(dest)
                if output.crop(crop).getchannel('A').getextrema() == (255, 255):
                    tile.putalpha(255)
                output.paste(tile, tuple(crop))
            candidates[item['id']] = project.put(encode(output))

    with project.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for item in sheet:
            eid = item['id']
            plan = (
                head
                if eid == row['id']
                else json.loads(
                    db.execute('SELECT data FROM atlas_work WHERE job=? AND entry=?', (jid, eid)).fetchone()[
                        0
                    ]
                )
            )
            plan.pop('sheet', None)
            plan['sheetDone'] = True
            plan['editBounds'] = [crop for crop, _, _ in item['pieces']]
            if eid in candidates:
                plan.update(candidate=candidates[eid], sheetCount=len(sheet))
            store(db, jid, eid, plan)
        db.execute("UPDATE work SET remote='' WHERE job=? AND entry=?", (jid, row['id']))
