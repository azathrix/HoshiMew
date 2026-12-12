"""Text task planning. Only send unresolved, context-compatible strings to the model."""

from . import auto_translate
from . import project_formats as fmt


class TermIndex:
    """Index short prefixes once for large per-project dictionaries."""

    def __init__(self, terms):
        self.buckets = {}
        for i, term in enumerate(terms):
            word = term['source'].casefold()
            if word:
                self.buckets.setdefault(word[:3], []).append((i, word, term))

    def match(self, source):
        corpus = source.casefold()
        keys = {corpus[i : i + n] for i in range(len(corpus)) for n in (1, 2, 3)}
        matches = sorted(
            (i, term)
            for key in keys
            for i, word, term in self.buckets.get(key, ())
            if auto_translate.matches_term(word, corpus)
        )
        return [{'source': term['source'], 'translation': term['target']} for _, term in matches]


def group_rows(db, batch, glossary, force, policy, language):
    values, groups, hits = {}, {}, set()
    for row in batch:
        rid = str(row['id'])
        source = row['source']
        if force:
            groups[rid] = [row]
            continue
        # Only exact, valid dictionary replacements may bypass a translation call.
        if source in glossary:
            try:
                fmt.validate_ai(row['reader'], source, glossary[source], language)
            except ValueError:
                pass
            else:
                values[rid] = glossary[source]
                hits.add(rid)
                continue
        if row['status'] == 'draft':
            groups[rid] = [row]
            continue
        reader = fmt.READERS[row['reader']]
        field = reader.memory_key(row['slot']) if hasattr(reader, 'memory_key') else None
        signature = rid if field is None else (row['asset'], field, source)
        groups.setdefault(signature, []).append(row)
    for sig, group in list(groups.items()):
        if isinstance(sig, str):
            continue
        asset, field, source = sig
        match = fmt.READERS[group[0]['reader']].memory_filter
        cached = db.execute(
            'SELECT '
            + auto_translate.reusable_sql(policy['memory'] == 'approved')
            + """ FROM entries WHERE asset=? AND source=? AND active=1 AND target!=''
            AND status IN ('approved','draft') AND """
            + match,
            (asset, source, field),
        ).fetchone()[0]
        if cached:
            try:
                fmt.validate_ai(group[0]['reader'], source, cached, language)
            except ValueError:
                continue
            for row in group:
                values[str(row['id'])] = cached
                hits.add(str(row['id']))
            del groups[sig]
    return values, groups, hits


def compact_request(batch):
    """Keep durable IDs and protected symbols. Share repeated file context across entries."""
    if not batch.get('compact'):
        return batch
    result = {k: v for k, v in batch.items() if k not in ('compact', 'style') and v}
    path = batch['entries'][0].get('context', '').partition(' · ')[0]
    shared = path and all(row.get('context', '').startswith(path + ' · ') for row in batch['entries'])
    if shared:
        result['file'] = path
    rows = []
    for item in batch['entries']:
        row = dict(item)
        if shared:
            row['context'] = row['context'][len(path) + 3 :]
        if not row.get('protected'):
            row.pop('protected', None)
        rows.append(row)
    result['entries'] = rows
    if result.get('referenceOnly'):
        result['referenceOnly'] = [{k: v for k, v in r.items() if v} for r in result['referenceOnly'][:4]]
    return result
