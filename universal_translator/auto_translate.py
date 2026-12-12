"""Prepare cached sources and shape model requests while keeping stable project entry IDs."""

import json
import re

from .project_import import import_workspace, resolve_source


LINE_END = re.compile(r'\\+r\\+n|\\+n|\r\n?|\n')


def restore_breaks(source, value):
    """Only normalize the representation. Counts and all other controls must still validate."""
    if not isinstance(value, str):
        return value
    original = LINE_END.findall(source)
    if not original or len(LINE_END.findall(value)) != len(original):
        return value
    breaks = iter(original)
    return LINE_END.sub(lambda _: next(breaks), value)


def repair_lines(info, key, body, reader='ldt'):
    """Keep the original separators outside the model for one failed multiline entry."""
    from . import project_ai as ai
    from . import project_formats as fmt

    (entry,) = body['entries']
    parts = re.split('(' + LINE_END.pattern + ')', entry['source'])
    rows = []
    positions = []
    for i in range(0, len(parts), 2):
        line = parts[i].strip()
        if not (re.search('[가-힣]',line) if reader=='ldt' else re.search('[a-zA-Z]',line)):
            continue
        positions.append(i)
        rows.append(
            dict(
                entry,
                id=f'{entry["id"]}.{i // 2 + 1}',
                source=line,
                protected=fmt.protected(reader, line),
                repair='逐行翻译，不要合并行或增加换行',
            )
        )
    if not rows or len(rows) > 64:
        return ai.translate_text(info, key, body)
    batch = dict(body, entries=rows, referenceOnly=[{'source': entry['source']}, *body['referenceOnly']])
    values = ai.translate_text(info, key, batch)
    for i, row in zip(positions, rows, strict=True):
        target = values.get(row['id'])
        if not isinstance(target, str) or not target.strip() or LINE_END.search(target):
            return {}
        parts[i] = parts[i].replace(row['source'], target.strip(), 1)
    return {entry['id']: ''.join(parts)}


def matches_term(word, corpus):
    if not word or word not in corpus:
        return False
    # A one-syllable Korean name can also be part of a completely unrelated word.
    if len(word) == 1 and '가' <= word <= '힣':
        return bool(re.search(r'(?<![가-힣])' + word + r'(?![가-힣])', corpus))
    if word.isascii() and word[0:1].isalnum() and word[-1:].isalnum():
        return bool(re.search(r'(?<![a-z0-9])' + re.escape(word) + r'(?![a-z0-9])',corpus))
    return True


def glossary_for(terms, corpus):
    folded = corpus.casefold()
    return [
        {'source': term['source'], 'translation': term['target']}
        for term in terms
        if matches_term(term['source'].casefold(), folded)
    ]


def compatible_candidate(name, target, glossary):
    # Reject conflicting AI suggestions, never rewrite a player's preferred term.
    return all(
        term['translation'] in target
        for term in glossary
        if len(term['source']) >= 2 and term['source'] in name
    )


def policy(cfg):
    return {'batchSize': 16, 'charBudget': 6000, 'compact': True, 'memory': 'fallback', 'guide': ''} | json.loads(
        cfg.get('textPolicy', '{}')
    )


def scope_prefix(row):
    slot = row['slot']
    if row['reader'] == 'ldt':
        return slot.partition('/')[0] + '/'
    if row['reader'] == 'ftb':
        return slot.rsplit('/', 2)[0] + '/'
    if row['reader'] == 'ftb-lang':
        key = slot.rsplit('/', 1)[0]
        return key.rsplit('.', 1)[0] + '.' if '.' in key else key + '/'
    return ''


def text_batch(rows, options):
    first = rows[0]
    size = 0
    result = []
    for row in rows:
        if result and (
            row['asset'] != first['asset']
            or bool(row['last_error']) != bool(first['last_error'])
            or (first['last_error'] and (len(result) >= 4 or LINE_END.search(first['source']) or LINE_END.search(row['source'])))
            or size + len(row['source']) > options['charBudget']
        ):
            break
        if row['reader'] in ('ftb', 'ftb-lang') and scope_prefix(row) != scope_prefix(first):
            break
        result.append(row)
        size += len(row['source'])
    return result


def references(db, rows):
    # Slot-prefix ranges use the (asset, slot) index even for very large LDT files.
    prefixes = dict.fromkeys(scope_prefix(row) for row in rows)
    excluded = {r['id'] for r in rows}
    refs = []
    if rows[0]['reader']=='lang':
        import heapq
        # Prefer adjacent item variants from the same mod over unrelated global glossaries.
        words={w.casefold() for r in rows for w in r['source'].split() if len(w)>2}
        examples=db.execute("""SELECT slot,source,CASE WHEN status='approved' THEN target ELSE existing END
             FROM entries WHERE asset=? AND active AND (existing!='' OR status='approved')
             AND length(source)<=100 ORDER BY id LIMIT 3000""",(rows[0]['asset'],))
        slots={r['slot'] for r in rows}
        related={s.replace('_wall_', '_') for s in slots}
        ranked=((len(words.intersection(src.casefold().split()))+100*int(slot in related),slot,src,target)
                for slot,src,target in examples if target and target!=src and slot not in slots)
        return [dict(slot=k,source=s,translation=t[:160]) for score,k,s,t in heapq.nlargest(10,ranked) if score]
    for prefix in prefixes:
        if not prefix:
            continue
        for row in db.execute(
            """SELECT id,slot,source,CASE WHEN status='approved' THEN target ELSE existing END
                FROM entries WHERE asset=? AND active=1 AND slot>=? AND slot<? ORDER BY slot LIMIT 20""",
            (rows[0]['asset'], prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)),
        ):
            if row[0] not in excluded:
                refs.append(dict(slot=row[1], source=row[2][:240], translation=(row[3] or '')[:240]))
            if len(refs) >= 8:
                return refs
    return refs


def reusable_sql(approved_only):
    # Prefer unambiguous approved results. Conflicting approvals deliberately have no winner.
    draft = 'NULL' if approved_only else 'CASE WHEN min(target)=max(target) THEN min(target) END'
    return (
        """CASE WHEN count(*) FILTER (WHERE status='approved')>0 THEN
        CASE WHEN min(target) FILTER (WHERE status='approved')=max(target) FILTER (WHERE status='approved')
        THEN min(target) FILTER (WHERE status='approved') END ELSE """
        + draft
        + ' END'
    )


def fill_memory(p, activity, options):
    last = activity.saved.get('memoryAsset', 0)
    reused = activity.saved.get('memoryCount', 0)
    choice = reusable_sql(options['memory'] == 'approved')
    with p.db() as db:
        assets = db.execute(
            """SELECT a.id,a.path FROM assets a WHERE a.active=1 AND a.reader='ldt'
                AND a.id>? AND EXISTS (SELECT 1 FROM entries e WHERE e.asset=a.id AND e.active=1
                AND e.target='' AND e.status IN ('missing','changed')) ORDER BY a.id""",
            (last,),
        ).fetchall()
        for index, (asset, path) in enumerate(assets):
            activity(current='匹配同表旧译 · ' + path, done=index, total=len(assets))
            db.execute('BEGIN IMMEDIATE')
            db.execute(
                """WITH memory AS MATERIALIZED (
                SELECT source,substr(slot,instr(slot,'/')+1) AS field,"""
                + choice
                + """ AS translation
                FROM entries WHERE asset=? AND active=1 AND target!='' AND status IN ('approved','draft')
                GROUP BY source,field)
                UPDATE entries AS e SET target=m.translation,status='draft',rev=e.rev+1 FROM memory m
                WHERE e.asset=? AND e.active=1 AND e.target='' AND e.status IN ('changed','missing')
                AND e.source=m.source AND substr(e.slot,instr(e.slot,'/')+1)=m.field AND m.translation IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM work w JOIN jobs j ON j.id=w.job WHERE w.entry=e.id
                AND w.rev=e.rev AND w.state='pending' AND j.state NOT IN ('cancelled','done'))""",
                (asset, asset),
            )
            reused += db.execute('SELECT changes()').fetchone()[0]
            activity(memoryCount=reused, memoryAsset=asset, done=index + 1)
            activity.checkpoint(db)
            db.commit()
    return reused


def prepare(p, source, activity):
    def advance(phase, **stats):
        with p.task_lock:
            activity(phase=phase, done=0, total=0, **stats)
            activity.saved = dict(activity.progress)
        with p.db() as db:
            activity.checkpoint(db)

    phase = activity.saved.get('phase', 'scan')
    if phase == 'scan':
        p.scan(activity)
        # Scanner and importer both own a 'done' counter. Reset at every phase boundary.
        advance('import', current='检查旧成果')
        phase = 'import'
    if phase == 'import':
        if source:
            selected = resolve_source(p, source)
            import_workspace(p, selected['path'], activity)
        advance('memory', current='匹配工程旧译')
    n = fill_memory(p, activity, policy(p.settings()))
    return f'补译准备完成 · 工程内复用 {n:,} 条，可确认剩余范围'
