"""Track reviewed drafts, keeping paid first passes separate from published translations."""

import hashlib
import json
import math

from . import auto_translate
from . import project_formats as fmt


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def profile(cfg):
    policy = json.loads(cfg.get('aiPolicy', '{}'))
    roles = policy.get('roles', {})
    prompts = policy.get('prompts', {})
    return digest(
        [
            json.loads(cfg.get('text', '{}')),
            auto_translate.policy(cfg)['guide'],
            [(roles.get(k), prompts.get(k)) for k in ('text', 'proof', 'fallback')],
        ]
    )


def remember(db, jid, cfg, terms):
    glossary = {row['source']: row['target'] for row in terms}
    fingerprint = digest(glossary)
    db.execute(
        'INSERT OR IGNORE INTO ai_terms VALUES (?,?)', (fingerprint, json.dumps(glossary, ensure_ascii=False))
    )
    db.execute('INSERT OR IGNORE INTO ai_runs VALUES (?,?,?)', (jid, profile(cfg), fingerprint))


def affected(db, cfg, terms):
    # A successful work item increments the revision exactly once. Later edits,
    # imports and approvals must never be included as unmodified machine drafts.
    result = []
    active = profile(cfg)
    current = {row['source']: row['target'] for row in terms}
    signature = digest(current)
    changes = {}
    jobs = db.execute(
        'SELECT job,profile,vocab FROM ai_runs WHERE profile!=? OR vocab!=?', (active, signature)
    )
    for job, old, ref in jobs:
        if old == active and ref not in changes:
            before = json.loads(db.execute('SELECT data FROM ai_terms WHERE id=?', (ref,)).fetchone()[0])
            changes[ref] = [
                s.casefold() for s in before.keys() | current.keys() if before.get(s) != current.get(s)
            ]
        rows = db.execute(
            """SELECT e.id,e.rev,e.source FROM work w JOIN entries e ON w.entry=e.id
             JOIN assets a ON a.id=e.asset WHERE w.job=? AND w.state='done' AND e.active AND a.active
             AND e.rev=w.rev+1 AND e.status='draft' AND a.reader IN ('lang','ldt','ftb','ftb-lang')
             AND NOT EXISTS (SELECT 1 FROM work x JOIN jobs j ON x.job=j.id WHERE x.entry=e.id
              AND x.rev=e.rev AND x.state='pending' AND j.state NOT IN ('done','cancelled'))""",
            (job,),
        )
        for eid, rev, source in rows:
            if old == active:
                folded = source.casefold()
                if not any(auto_translate.matches_term(s, folded) for s in changes[ref]):
                    continue
            result.append((eid, rev))
    return result


def estimate(db, query, args, cfg):
    options = auto_translate.policy(cfg)
    policy = json.loads(cfg.get('aiPolicy', '{}'))
    parallel = policy.get('parallel', 1)
    calls = 0
    for reader, n, chars in db.execute(
        'SELECT a.reader,count(*),sum(length(e.source))' + query + ' GROUP BY a.id', args
    ):
        if fmt.READERS[reader].kind == 'text':
            batches = max(math.ceil(n / options['batchSize']), math.ceil(chars / options['charBudget']))
            calls += min(n, batches * parallel)
    done = db.execute("""SELECT count(*) FROM entries e JOIN assets a ON e.asset=a.id
         WHERE e.active AND a.active AND a.reader!='image-text' AND e.status IN ('draft','approved','existing','no_text')""").fetchone()[
        0
    ]
    return dict(textCalls=calls, covered=done, batchSize=options['batchSize'], parallel=parallel)


def review(session, callback, settings, key, batch):
    """A failed reviewer can resume from the exact prompt without retranslating."""
    from . import project_ai as ai
    import uuid

    fields = {k: v for k, v in batch.items() if k != 'batchId'}
    marker = digest(
        [
            session.jid,
            fields,
            settings.get('address'),
            settings.get('model'),
            session.options['prompts'].get('text'),
        ]
    )
    with session.p.db() as db:
        saved = db.execute('SELECT draft FROM proof_cache WHERE id=?', (marker,)).fetchone()
    if saved:
        values = json.loads(saved[0])
    else:
        values = session.text(callback, settings, key, batch, 'text')
        if values:
            with session.p.db() as db:
                db.execute(
                    'INSERT OR REPLACE INTO proof_cache VALUES(?,?,?)',
                    (marker, session.jid, json.dumps(values, ensure_ascii=False)),
                )
    selected = [dict(row, draft=values[row['id']]) for row in batch['entries'] if values.get(row['id'])]
    if not selected:
        return values
    session.stage(f'AI 校对 · {len(selected)} 条' + (' · 沿用已存初译' if saved else ''))
    body = dict(
        batch,
        batchId=uuid.uuid4().hex,
        entries=selected,
        style=batch.get('style', '')
        + '\n逐条校对 draft。对照原文核查漏译、含义相反、数字、术语、同一按钮各状态及占位符。只改有问题的译文，正确的原样返回，每条都要返回。',
    )
    def proof(part, depth=0):
        try:
            return session.text(callback, settings, key, part, 'proof')
        except ai.RequestTooLarge as exc:
            rows = part['entries']
            if len(rows) == 1 or depth == 5:
                raise ValueError('校对请求仍过大，请缩短校对提示。重试可复用初译') from exc
            session.stage(f'校对请求过大 · 拆分 {len(rows)} 条，沿用初译')
            middle = (len(rows) + 1) // 2
            result = {}
            for chunk in (rows[:middle], rows[middle:]):
                subset = dict(part, batchId=uuid.uuid4().hex, entries=chunk, referenceOnly=[])
                result.update(proof(subset, depth + 1))
            return result

    # A malformed review must not trigger the first-pass translation repair path.
    edited = {}
    missing = selected
    for attempt in range(2):
        if attempt:
            session.stage(f'补校漏项 · {len(missing)} 条')
            body = dict(body, batchId=uuid.uuid4().hex, entries=missing)
        try:
            edited.update(proof(body))
        except ai.BatchFormatError as exc:
            if attempt:
                raise ValueError('校对回复格式错误，重试可复用初译') from exc
        missing = [
            row
            for row in missing
            if not isinstance(edited.get(row['id']), str) or not edited[row['id']].strip()
        ]
        if not missing:
            break
    if missing:
        raise ValueError('校对回复缺少条目，重试可复用初译')
    changed = protected = 0
    for row in selected:
        rid = row['id']
        val = edited[rid]
        reader = getattr(session, 'reader', 'png')
        if reader in ('ldt', 'ftb', 'ftb-lang', 'lang'):
            val = auto_translate.restore_breaks(row['source'], val)
        try:
            fmt.validate_ai(reader, row['source'], val, batch['sourceLanguage'])
        except ValueError:
            protected += 1
            continue
        changed += int(values[rid] != val)
        values[rid] = val
    with session.p.db() as db:
        db.execute('DELETE FROM proof_cache WHERE id=?', (marker,))
        db.execute(
            """INSERT INTO proof_stats VALUES (?,?,?,?) ON CONFLICT(job) DO UPDATE SET
            reviewed=reviewed+excluded.reviewed, changed=changed+excluded.changed,
            rejected=rejected+excluded.rejected""",
            (session.jid, len(selected), changed, protected),
        )
    return values
