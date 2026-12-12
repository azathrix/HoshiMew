import hashlib
from pathlib import Path

from .formats import ldt_layout, read_config, resource_tables, text_cells


def audit_resources(source: Path, config_path: Path, previous: Path | None = None) -> dict:
    config = read_config(config_path)
    baseline = {}
    if previous is not None:
        for path, data in resource_tables(previous):
            baseline[path] = ldt_layout(data)
    entries = {}
    missing_configured = set(config)
    for path, data in resource_tables(source):
        table = Path(path).stem.upper()
        layout = ldt_layout(data)
        configured = config.get(table, set())
        if len(set(layout.names)) != len(layout.names):
            raise ValueError(f'{path} 的 LDT 表头含重复字段名')
        fields = {name: dict(type=kind, configured=name in configured, koreanCells=0, examples=[])
                  for name, kind in zip(layout.names, layout.types)}
        for cell in text_cells(data):
            field = fields[cell.field]
            field['koreanCells'] += 1
            sample = cell.text[:160]
            if len(field['examples']) < 3 and sample not in field['examples']:
                field['examples'].append(sample)
        old = baseline.get(path)
        missing_configured.discard(table)
        entries[path] = dict(
            rows=layout.rows, sha256=hashlib.sha256(data).hexdigest(), fields=fields,
            invalidConfigured=sorted(name for name in configured if name not in fields or fields[name]['type'] != 1),
            new=previous is not None and old is None,
            changedSchema=old is not None and (old.names != layout.names or old.types != layout.types),
        )
    if not entries:
        raise ValueError('源资源中找不到 LDT')
    return dict(source=str(source.resolve()), previous=str(previous.resolve()) if previous else None,
                entries=entries, removed=sorted(baseline.keys() - entries.keys()),
                missingConfiguredTables=sorted(missing_configured))
