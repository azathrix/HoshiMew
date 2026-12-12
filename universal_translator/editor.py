import json
import os
import threading
from pathlib import Path
from uuid import uuid4

from . import image_entries, model_center, picture_regions, project_ai, project_apply, project_jobs, workflow
from . import project_formats as formats
from .project import Project
from .project_ai import Credentials
from .project_formats import READERS
from .project_import import resolve_source
from .plugin_store import BASE, PluginStore, parse_catalog
from . import network
from .downloads import metadata


class Editor:
    def __init__(self, shared):
        self.shared = shared
        self.credentials = Credentials(shared.path.parent / 'credentials')
        self.plugin_dir = shared.path.parent / 'plugins'
        self.plugin_dir.mkdir(exist_ok=True)
        self.store = PluginStore(shared.path.parent)
        self.plugin_errors = self.store.errors
        import importlib.util

        tables = (formats.PROFILES, formats.READERS, formats.EXTENSIONS, formats.ADAPTERS, formats.PLUGINS)
        for path in sorted(self.plugin_dir.glob('*.py')):
            snapshot = [table.copy() for table in tables]
            try:
                spec = importlib.util.spec_from_file_location('local_reader_' + path.stem, path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                module.register(formats)
            except Exception as exc:
                for table, previous in zip(tables, snapshot):
                    table.clear()
                    table.update(previous)
                self.plugin_errors.append(f'{path.name}：{exc}')
        self.plugin_signature = ':'.join(
            formats.digest(f.read_bytes()) for f in sorted(self.plugin_dir.glob('*.py'))
        )
        self.p = None
        self.token = ''
        self.lock = threading.RLock()
        self.lockfile = None
        self.history = shared.path.parent / 'projects.json'
        self.recent = json.loads(self.history.read_text('utf8')) if self.history.is_file() else []
        self.start_error = ''
        if self.recent and (Path(self.recent[0]['root']) / 'project.sqlite3').is_file():
            try:
                self.open({'root': self.recent[0]['root']})
            except (ValueError, OSError) as exc:
                self.start_error = str(exc)

    def open(self, data, create=False):
        root = Path(data['root']).resolve()
        if self.p and self.p.root == root:
            return
        if self.p and self.p.operation:
            raise ValueError('当前工程仍在扫描或构建，请稍后切换')
        if self.p and any(j['state'] == 'running' for j in project_jobs.jobs(self.p)):
            raise ValueError('请先暂停正在运行的任务，再切换工程')
        p = (
            Project.create(root, data['name'], data['source'], data['game'], self.shared, self.credentials)
            if create
            else Project(root, self.shared, self.credentials)
        )
        p.plugin_signature = self.plugin_signature
        handle = (root / '.editor.lock').open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise ValueError('此工程已在另一个编辑器中打开') from None
        try:
            cfg = p.settings()
        except Exception:
            handle.close()
            raise
        if self.p:
            self.p.stopping.set()
            self.p.event.set()
            self.p.worker.join(1)
            if self.p.worker.is_alive():
                self.p.stopping.clear()
                handle.close()
                raise ValueError('正在保存当前批次，请稍后切换工程')
            self.lockfile.close()
        self.lockfile = handle
        self.p = p
        self.start_error = ''
        self.token = uuid4().hex
        self.recent = [{'root': str(root), 'name': cfg['name'], 'game': cfg['game']}] + [
            r for r in self.recent if r['root'] != str(root)
        ][:9]
        tmp = self.history.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.recent, ensure_ascii=False), encoding='utf8')
        tmp.replace(self.history)
        project_jobs.start(p)

    def dispatch(self, method, action, data):
        if method == 'GET' and action == 'plugin-progress':
            return self.store.transfer.progress.copy()
        if method == 'GET' and action == 'network':
            return network.settings()
        if method == 'POST' and action == 'network':
            return network.configure(self.shared.path.parent, data)
        if method == 'POST' and action == 'network-test':
            cfg = network.validate(data)
            catalog = parse_catalog(metadata(BASE + 'catalog.json', 256 * 1024, cfg))
            return {'plugins': len(catalog)}
        if (method == 'GET' and action == 'plugin-list') or (
            method == 'POST' and action in {'plugin-refresh','plugin-install','plugin-import','plugin-remove','plugin-rollback'}
        ):
            return self.store.dispatch(action, data)
        # Progress reads use a WAL snapshot, even while another request waits for a writer.
        if method == 'GET' and action == 'progress':
            p = self.p
            if not p or data.get('token') != self.token:
                raise ValueError('请重新打开工程')
            return {
                'jobs': project_jobs.jobs(p),
                'filtered': project_jobs.jobs(p, data.get('state', ''), data.get('limit', 40))
                if data.get('state') or int(data.get('limit', 40)) > 40
                else None,
                'diagnostics': dict(p.diagnostic_stages),
                'operation': p.operation,
                'message': p.message,
                'error': p.last_error,
                'output': p.last_output,
            }
        if method == 'POST' and action == 'ai-test':
            with self.lock:
                p = self.p
                if not p or data.get('token') != self.token:
                    raise ValueError('请重新打开工程')
                lock = p.diagnostics.get(data.get('kind'))
                if not lock or not lock.acquire(blocking=False):
                    raise ValueError('此接口的测试正在进行')
            try:
                kind = data['kind']
                p.diagnostic_stages[kind] = '等待模型接口响应'
                return project_ai.diagnose(p, data, lambda stage: p.diagnostic_stages.update({kind: stage}))
            finally:
                p.diagnostic_stages.pop(kind, None)
                lock.release()
        if method == 'POST' and action in {'job', 'jobs-control'}:
            p = self.p
            if not p or data.get('token') != self.token:
                raise ValueError('请重新打开工程')
            if action == 'jobs-control':
                return project_jobs.control_many(p, data.get('ids'), data.get('action'))
            project_jobs.control(p, data['id'], data['action'])
            return {'ok': True}
        with self.lock:
            if method == 'POST' and action == 'check-restart':
                if self.p:
                    with self.p.db() as db:
                        busy = db.execute("SELECT 1 FROM jobs WHERE state IN ('running','queued') LIMIT 1").fetchone()
                    if self.p.operation or busy:
                        raise ValueError('请先暂停或等待正在进行的工程任务完成')
                return {'ok': True}
            if method == 'GET' and action == 'home':
                return {
                    'profiles': formats.PROFILES,
                    'pluginDirectory': str(self.plugin_dir),
                    'pluginErrors': self.plugin_errors,
                    'recent': self.recent,
                    'token': self.token,
                    'error': self.start_error,
                    'project': self.p.overview() if self.p else None,
                }
            if method == 'POST' and action in {'open', 'create'}:
                self.open(data, action == 'create')
                return {'token': self.token}
            p = self.p
            if not p or data.get('token') != self.token:
                raise ValueError('请重新打开工程')
            if method == 'GET':
                if action == 'workflow-preview':
                    return workflow.preview(p, int(data['id']))
                if action == 'workflow-report':
                    return workflow.report(p, int(data['id']))
                if action == 'ai-center':
                    return model_center.summary(p)
                if action == 'overview':
                    return p.overview()
                if action == 'job-status':
                    return next(iter(project_jobs.jobs(p, jid=int(data['id']))), None)
                if action == 'assets':
                    with p.db() as db:
                        return [
                            dict(r)
                            for r in db.execute(
                                'SELECT id,path FROM assets WHERE active=1 AND grp=? AND reader=? ORDER BY path LIMIT 81 OFFSET ?',
                                (data['group'], data['reader'], max(0, int(data.get('offset', 0)))),
                            )
                        ]
                if action == 'job-detail':
                    with p.db() as db:
                        rows = db.execute(
                            """SELECT e.slot,a.path,w.state,w.error,aw.data FROM work w
                               JOIN entries e ON w.entry=e.id JOIN assets a ON e.asset=a.id
                               LEFT JOIN atlas_work aw ON aw.job=w.job AND aw.entry=w.entry
                               WHERE w.job=? ORDER BY CASE w.state WHEN 'failed' THEN 0
                               WHEN 'stale' THEN 1 ELSE 2 END,w.entry LIMIT 100""",
                            (data['id'],),
                        )
                        items = []
                        for row in rows:
                            item = dict(row)
                            plan = json.loads(item.pop('data') or '{}')
                            if plan.get('kind'):
                                item['analysis'] = {
                                    k: plan.get(k) for k in ('kind', 'quality', 'reused', 'cached')
                                }
                            if plan.get('targets'):
                                item['labels'] = [
                                    {
                                        'source': name,
                                        'target': plan['targets'][i],
                                        'boxes': plan['boxes'][i],
                                        'fixed': i in plan.get('fixed', []),
                                        'raw': plan['raw'][i],
                                    }
                                    for i, name in enumerate(plan['names'])
                                ]
                            items.append(item)
                        return items
                if action == 'rows':
                    return p.page(data)
                if action == 'terms':
                    return p.terms(data.get('query', ''))[:250]
                if action == 'image-labels':
                    with p.db() as db:
                        db.execute('BEGIN')
                        return image_entries.label_rows(db, int(data['id']), int(data['rev']))
                if action == 'image':
                    with p.db() as db:
                        row = db.execute(
                            """SELECT e.source,e.target,e.previous,a.reader FROM entries e JOIN assets a ON a.id=e.asset
                                            WHERE e.id=?""",
                            (data['id'],),
                        ).fetchone()
                    side = data.get('side')
                    if (
                        not row
                        or READERS[row['reader']].kind != 'image'
                        or side not in {'source', 'target', 'previous'}
                        or not row[side]
                    ):
                        raise ValueError('找不到此图片版本')
                    return p.blob(row[side]).read_bytes()
            else:
                if action == 'image-labels':
                    return image_entries.save_labels(p, data)
                if action == 'workflow':
                    return {'id': workflow.start(p, data.get('configure', False))}
                if action == 'workflow-confirm':
                    return workflow.confirm(p, data)
                if action == 'model-save':
                    return model_center.save_model(p, data)
                if action == 'model-policy':
                    model_center.set_policy(p, data)
                    return {'ok': True}
                if action == 'model-terms':
                    return model_center.accept_terms(p, data['items'], data.get('discard', False))
                if action == 'extract-terms':
                    return {'id': project_jobs.enqueue_operation(p, 'terms')}
                if action == 'scan':
                    return {'id': project_jobs.enqueue_operation(p, 'scan')}
                elif action == 'recovery-info':
                    return project_apply.recovery_info(p, data['target'])
                elif action == 'prepare':
                    legacy = p.settings().get('legacySource', '')
                    return {'id': project_jobs.enqueue_operation(p, 'prepare', legacy)}
                elif action in {'build', 'apply', 'recover'}:
                    target = str(project_apply.target(p, data.get('target'))) if action != 'build' else ''
                    return {'id': project_jobs.enqueue_operation(p, action, target)}
                elif action == 'export':
                    folder = Path(data.get('path') or p.root / 'exports').resolve()
                    if folder.exists() and not folder.is_dir():
                        raise ValueError('请选择导出目录')
                    return {'id': project_jobs.enqueue_operation(p, 'export', str(folder))}
                elif action == 'archive-jobs':
                    return {'count': project_jobs.archive(p, data.get('state', ''))}
                elif action == 'import-preview':
                    return resolve_source(p, data['path'])
                elif action == 'queue-preview':
                    return project_jobs.preview(p, data)
                elif action == 'image-sequence':
                    return p.image_sequence(data)
                elif action == 'image-page':
                    return p.image_page(data['ids'])
                elif action == 'queue':
                    return {'count': project_jobs.enqueue(p, data)}
                elif action in {'edit', 'approve', 'ignore', 'restore'}:
                    p.edit(data, action)
                elif action == 'import':
                    source = resolve_source(p, data['path'])
                    if data.get('confirmed') and source != data['confirmed']:
                        raise ValueError('成果来源已变化，请重新核对')
                    return {'id': project_jobs.enqueue_operation(p, 'import', source['path'])}
                elif action == 'layout':
                    layout = data['layout']
                    if not isinstance(layout, dict) or len(json.dumps(layout)) > 9000:
                        raise ValueError('布局参数无效')
                    with p.db() as db:
                        db.execute(
                            "INSERT OR REPLACE INTO config VALUES ('dockLayout',?)", (json.dumps(layout),)
                        )
                elif action == 'region':
                    picture_regions.add(p, data)
                elif action == 'settings':
                    if p.operation:
                        raise ValueError('工程操作正在进行')
                    p.configure(data)
                elif action == 'term':
                    p.save_term(data)
                else:
                    raise ValueError('未知工程操作')
                return {'ok': True}
            raise ValueError('未知工程查询')
