"""Text entries associated with a PNG. Only the composed bitmap is written to a game."""

import hashlib
import json


def ensure_tables(db):
    db.execute('CREATE TABLE IF NOT EXISTS image_cache(key TEXT PRIMARY KEY,data TEXT NOT NULL)')
    db.execute("""CREATE TABLE IF NOT EXISTS image_notes(
        parent INTEGER PRIMARY KEY REFERENCES entries(id),data TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS image_labels(
        entry INTEGER PRIMARY KEY REFERENCES entries(id),parent INTEGER NOT NULL REFERENCES entries(id),
        boxes TEXT NOT NULL, custom INTEGER DEFAULT 0)""")
    db.execute('CREATE INDEX IF NOT EXISTS image_parents ON image_labels(parent)')


def upgrade(db):
    if db.execute("SELECT 1 FROM config WHERE key='imageTextVersion'").fetchone():
        return
    # Recover already-paid 0.2.9 button transcriptions only for the exact current revision.
    for parent, source, data in db.execute("""SELECT e.id,e.source,aw.data FROM atlas_work aw
        JOIN work w ON w.job=aw.job AND w.entry=aw.entry JOIN entries e ON e.id=w.entry
        JOIN assets a ON a.id=e.asset WHERE e.active AND a.active AND a.reader='png'
        AND w.state='done' AND e.rev=w.rev+1 AND e.target!='' ORDER BY aw.job"""):
        plan = json.loads(data)
        if plan.get('source') == source and plan.get('targets'):
            plan.update(kind='buttons', count=len(set(plan['names'])), quality='沿用原有图集识字记录')
            publish(db, parent, plan)
    db.execute("INSERT OR IGNORE INTO config VALUES ('imageTextVersion','1')")


def fingerprint(*items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def get_cache(p, key):
    with p.db() as db:
        row = db.execute('SELECT data FROM image_cache WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def lookup_many(p, keys):
    if not keys:
        return {}
    with p.db() as db:
        return {
            k: json.loads(data)
            for k, data in db.execute(
                'SELECT key,data FROM image_cache WHERE key IN (SELECT value FROM json_each(?))',
                (json.dumps(list(keys)),),
            )
        }


def remember(db, key, value):
    db.execute(
        'INSERT OR REPLACE INTO image_cache VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False))
    )


def overrides(p, parent):
    with p.db() as db:
        return dict(
            db.execute(
                """SELECT e.source,e.target FROM entries e JOIN image_labels i ON i.entry=e.id
            WHERE i.parent=? AND e.active=1 AND e.status!='ignored' AND (i.custom OR e.status='approved')""",
                (parent,),
            )
        )


def clear_links(db, parent):
    db.execute(
        'UPDATE entries SET active=0 WHERE id IN (SELECT entry FROM image_labels WHERE parent=?)', (parent,)
    )
    db.execute('DELETE FROM image_notes WHERE parent=?', (parent,))


def publish(db, parent, plan):
    """Run inside the same revision-guarded transaction as the image result."""
    clear_links(db, parent)
    if not plan:
        return
    summary = {
        k: plan[k] for k in ('kind', 'quality', 'reused', 'fixed', 'source', 'count', 'cached') if k in plan
    }
    db.execute('INSERT INTO image_notes VALUES (?,?)', (parent, json.dumps(summary, ensure_ascii=False)))
    if not plan.get('targets'):
        return
    row = db.execute(
        'SELECT a.*,e.slot FROM entries e JOIN assets a ON a.id=e.asset WHERE e.id=?', (parent,)
    ).fetchone()
    aid = db.execute(
        """INSERT INTO assets(reader,grp,path,container,hash,existing_hash)
        VALUES ('image-text',?,?,?,?,?) ON CONFLICT(reader,grp,path) DO UPDATE SET
        active=1,container=excluded.container,hash=excluded.hash RETURNING id""",
        (row['grp'], row['path'], row['container'], row['hash'], row['existing_hash']),
    ).fetchone()[0]
    merged = {}
    for name, target, boxes in zip(plan['names'], plan['targets'], plan['boxes'], strict=True):
        merged.setdefault(name, (target, []))[1].extend(boxes)
    for name, (target, boxes) in merged.items():
        slot = row['slot'] + '/' + fingerprint(name)[:16]
        eid = db.execute(
            """INSERT INTO entries(asset,slot,source,existing,target,status) VALUES (?,?,?,'',?,'draft')
            ON CONFLICT(asset,slot) DO UPDATE SET active=1,rev=entries.rev+1,
            previous=CASE WHEN entries.target!=excluded.target THEN entries.target ELSE entries.previous END,
            target=excluded.target,status=CASE WHEN entries.target=excluded.target AND entries.status IN ('approved','ignored')
            THEN entries.status ELSE 'draft' END RETURNING id""",
            (aid, slot, name, target),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO image_labels(entry,parent,boxes) VALUES (?,?,?) ON CONFLICT(entry)
            DO UPDATE SET parent=excluded.parent,boxes=excluded.boxes""",
            (eid, parent, json.dumps(boxes)),
        )


def enrich(db, rows):
    for row in rows:
        if row['reader'] == 'image-text':
            link = db.execute(
                """SELECT i.parent,i.boxes,e.asset FROM image_labels i JOIN entries e ON i.parent=e.id
                 WHERE i.entry=?""",
                (row['id'],),
            ).fetchone()
            if link:
                row.update(
                    parent=link['parent'], linkedAsset=link['asset'], positions=json.loads(link['boxes'])
                )
        elif row['reader'] == 'png':
            meta = db.execute('SELECT data FROM image_notes WHERE parent=?', (row['id'],)).fetchone()
            if meta:
                row['analysis'] = json.loads(meta[0])
                link = db.execute(
                    """SELECT e.asset FROM image_labels i JOIN entries e ON e.id=i.entry
                    WHERE i.parent=? AND e.active=1 LIMIT 1""",
                    (row['id'],),
                ).fetchone()
                if link:
                    row['linkedAsset'] = link[0]
    return rows


def changed(db, entries, custom=True):
    """Invalidate stale bitmaps and coalesce edits into a single queued render per parent."""
    parents = set()
    for eid in entries:
        link = db.execute(
            'UPDATE image_labels SET custom=? WHERE entry=? RETURNING parent', (int(custom), eid)
        ).fetchone()
        if link:
            parents.add(link[0])
    for parent in parents:
        row = db.execute(
            """UPDATE entries SET rev=rev+1,previous=coalesce(nullif(target,''),previous),
             target='',status='changed' WHERE id=? AND active=1 AND status!='ignored' RETURNING rev""",
            (parent,),
        ).fetchone()
        if not row:
            continue
        queued = db.execute(
            """SELECT job FROM work w JOIN jobs j ON j.id=w.job WHERE w.entry=?
            AND w.state='pending' AND j.name='图片排版 · 文字更新' AND j.state IN ('queued','paused')""",
            (parent,),
        ).fetchone()
        if queued:
            db.execute(
                "UPDATE work SET rev=?,remote='',remote_profile='' WHERE job=? AND entry=?",
                (row[0], queued[0], parent),
            )
            db.execute('DELETE FROM atlas_work WHERE job=? AND entry=?', (queued[0], parent))
        else:
            jid = db.execute("INSERT INTO jobs(name,state) VALUES ('图片排版 · 文字更新','queued')").lastrowid
            db.execute('INSERT INTO work(job,entry,rev) VALUES (?,?,?)', (jid, parent, row[0]))
    return bool(parents)


def label_rows(db, parent, rev):
    row = db.execute(
        """SELECT e.id FROM entries e JOIN assets a ON e.asset=a.id
              WHERE e.id=? AND e.rev=? AND e.active=1 AND a.active=1 AND a.reader='png' """,
        (parent, rev),
    ).fetchone()
    if not row:
        raise ValueError('图片已变化，请刷新后重新打开')
    rows = db.execute(
        """SELECT e.id,e.source,e.target,e.status,e.rev,i.boxes FROM image_labels i
                 JOIN entries e ON i.entry=e.id JOIN assets a ON e.asset=a.id
                 WHERE i.parent=? AND e.active=1 AND a.active=1 ORDER BY e.id""",
        (parent,),
    )
    return [dict(r) | {'boxes': json.loads(r['boxes'])} for r in rows]


def save_labels(p, data):
    from . import project_formats as fmt

    changes = data['changes']
    if not isinstance(changes, list) or not changes:
        raise ValueError('没有修改的译文')
    updated = []
    with p.db() as db:
        db.execute('BEGIN IMMEDIATE')
        labels = {r['id']: r for r in label_rows(db, data['id'], data['rev'])}
        for edit in changes:
            row = labels.pop(edit['id'], None)
            if not row or row['rev'] != edit['rev'] or row['status'] == 'ignored':
                raise ValueError('图片文字已更新或忽略，未保存本次修改')
            target = edit['target']
            if target == row['target']:
                continue
            fmt.validate('image-text', row['source'], target)
            db.execute(
                "UPDATE entries SET target=?,previous=target,status='draft',rev=rev+1 WHERE id=?",
                (target, row['id']),
            )
            updated.append(row['id'])
        if updated:
            changed(db, updated)
    if updated:
        p.event.set()
    return {'count': len(updated)}
