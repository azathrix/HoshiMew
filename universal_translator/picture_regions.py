from io import BytesIO

from PIL import Image


def box(slot):
    x, y, w, h = map(int, slot.removeprefix('region/').split(','))
    if min(x, y) < 0 or min(w, h) <= 0:
        raise ValueError('图片区域无效')
    return x, y, x + w, y + h


def encode(image):
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def crop(data, slot):
    rect = box(slot)
    with Image.open(BytesIO(data)) as image:
        if rect[2] > image.width or rect[3] > image.height:
            raise ValueError('翻译区域超出图片范围')
        return encode(image.crop(rect))


def add(p, data):
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            """SELECT e.*,a.reader FROM entries e JOIN assets a ON a.id=e.asset
                          WHERE e.id=? AND a.active=1 AND e.active=1""",
            (data['id'],),
        ).fetchone()
        if not row or row['rev'] != data['rev'] or row['reader'] != 'png' or row['slot'] != 'image':
            raise ValueError('请重新选择完整的源图')
        values = data['rect']
        if len(values) != 4 or any(type(x) != int for x in values):
            raise ValueError('请选择有效矩形')
        slot = 'region/' + ','.join(map(str, values))
        insert_region(db, p, row, slot)


def insert_region(db, p, row, slot):
    rect = box(slot)
    for (old,) in db.execute(
        "SELECT slot FROM entries WHERE asset=? AND active=1 AND status!='ignored' AND slot LIKE 'region/%'",
        (row['asset'],),
    ):
        r = box(old)
        if min(rect[2], r[2]) > max(rect[0], r[0]) and min(rect[3], r[3]) > max(rect[1], r[1]):
            raise ValueError('翻译区域与已有区域重叠')
    key = p.put(crop(p.blob(row['source']).read_bytes(), slot))
    db.execute(
        """INSERT INTO entries(asset,slot,source,existing,status) VALUES (?,?,?,'','missing')
                ON CONFLICT(asset,slot) DO UPDATE SET active=1,source=excluded.source,
                 status=CASE WHEN entries.target='' THEN 'missing' ELSE 'draft' END,rev=rev+1""",
        (row['asset'], slot, key),
    )
    if row['status'] in ('missing', 'changed'):
        db.execute("UPDATE entries SET status='ignored',rev=rev+1 WHERE id=?", (row['id'],))


def assemble(source, values, get):
    base = get(values['image']) if 'image' in values else source
    regions = [(k, v) for k, v in values.items() if k != 'image']
    if not regions:
        return base
    with Image.open(BytesIO(base)) as image:
        target = image.convert('RGBA')
    for slot, key in regions:
        rect = box(slot)
        with Image.open(BytesIO(get(key))) as patch:
            if patch.size != (rect[2] - rect[0], rect[3] - rect[1]):
                raise ValueError('译图区域尺寸不匹配')
            target.paste(patch.convert('RGBA'), rect[:2])
    return encode(target)
