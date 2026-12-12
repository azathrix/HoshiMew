import json
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from game_plugins.latale.formats import SPF_ENTRY
from test_workspace import ldt
from universal_translator import project_jobs as jobs
from universal_translator.project import Project
from universal_translator.project_ai import Credentials
from universal_translator.project_formats import digest
from universal_translator.project_import import import_workspace
from universal_translator.workspace import Workspace


def png(color):
    buffer = BytesIO()
    Image.new('RGBA', (8, 8), color).save(buffer, 'PNG')
    return buffer.getvalue()


class ProjectOperations(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.src = self.root / 'game'
        self.src.mkdir()
        self.p = Project.create(
            self.root / 'editor',
            'test',
            self.src,
            'latale',
            Workspace(self.root / 'shared.sqlite3'),
            Credentials(self.root / 'keys'),
        )

    def wait_state(self, state):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            row = jobs.jobs(self.p)[0]
            if row['state'] == state:
                return row
            time.sleep(0.02)
        self.fail((state, row))

    def stop_worker(self):
        self.p.stopping.set()
        self.p.event.set()
        self.p.worker.join(5)
        self.assertFalse(self.p.worker.is_alive())

    def test_visible_scan_pause_rollback_recovery_and_retry(self):
        (self.src / 'MAP_INFO.LDT').write_bytes(ldt('감옥'))
        (self.src / 'ITEM.LDT').write_bytes(ldt('지도'))
        with self.p.db() as db:
            db.execute('DROP TABLE operations')
            db.execute("UPDATE config SET value='2' WHERE key='schema'")
        self.assertEqual(self.p.settings()['schema'], '3')
        jid = jobs.enqueue_operation(self.p, 'scan')
        ingest = self.p.ingest
        entered, release = threading.Event(), threading.Event()

        def delayed(db, leaf, *args):
            if leaf.path == 'MAP_INFO.LDT':
                entered.set()
                self.assertTrue(release.wait(4))
            return ingest(db, leaf, *args)

        with patch.object(self.p, 'ingest', side_effect=delayed):
            jobs.start(self.p)
            try:
                self.assertTrue(entered.wait(4))
                row = self.wait_state('running')
                self.assertEqual(row['progress']['done'], 1)
                self.assertIn('MAP_INFO', row['progress']['current'])
                self.assertEqual(jobs.enqueue_operation(self.p, 'scan'), jid)
                jobs.control(self.p, jid, 'pause')
                release.set()
                self.wait_state('paused')
            finally:
                release.set()
                self.stop_worker()
        with self.p.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM containers').fetchone()[0], 1)
            # An abrupt exit leaves the active job marked running.
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (jid,))
        self.p = Project(self.p.root, self.p.shared, self.p.credentials)
        jobs.start(self.p)
        self.addCleanup(self.stop_worker)
        completed = self.wait_state('done')['progress']
        self.assertEqual(completed['reused'], 1)
        before = self.p.page({})['total']
        self.assertEqual(completed['added'], before)
        (self.src / 'MAP_INFO.LDT').write_bytes(b'broken')
        retry_id = jobs.enqueue_operation(self.p, 'scan')
        self.assertTrue(self.wait_state('failed')['error'])
        (self.src / 'MAP_INFO.LDT').write_bytes(ldt('번역', '지도'))
        jobs.control(self.p, retry_id, 'retry')
        updated = self.wait_state('done')['progress']
        self.assertEqual((updated['added'], updated['updated']), (1, 1))

    def test_bulk_actions_recheck_selection_and_keep_finished_output(self):
        with self.p.db() as db:
            ids = [db.execute('INSERT INTO jobs(name,state) VALUES (?,?)', (state, state)).lastrowid
                   for state in ('queued', 'paused', 'done', 'failed')]
        queued, paused, done, failed = ids
        output = self.p.root / 'builds' / 'existing'
        output.mkdir(parents=True)
        with self.p.db() as db:
            db.execute("INSERT INTO operations VALUES (?,'build','',?)", (done, json.dumps({'output': str(output)})))

        result = jobs.control_many(self.p, [*ids, queued], 'pause')
        self.assertEqual(result['changed'], [queued])
        self.assertEqual(set(result['skipped']), {paused, done, failed})
        self.assertEqual(jobs.control_many(self.p, ids, 'resume')['changed'], [queued, paused])
        self.assertEqual(jobs.control_many(self.p, ids, 'retry')['changed'], [failed])
        self.assertEqual(jobs.control_many(self.p, ids, 'cancel')['changed'], [queued, paused, failed])
        self.assertEqual(jobs.control_many(self.p, [done, paused], 'delete')['changed'], [done, paused])
        self.assertEqual({j['id'] for j in jobs.jobs(self.p)}, {queued, failed})
        self.assertEqual(jobs.control_many(self.p, [done], 'delete')['changed'], [])
        self.assertTrue(output.is_dir())
        for invalid in ([], [True], ['2'], [-1], list(range(1, 502))):
            with self.assertRaises(ValueError):
                jobs.control_many(self.p, invalid, 'delete')

    def test_delete_active_scan_at_checkpoint_and_protect_active_deployment(self):
        jid = jobs.enqueue_operation(self.p, 'scan')
        with self.p.db() as db:
            row = db.execute('SELECT j.id,o.* FROM jobs j JOIN operations o ON o.job=j.id').fetchone()
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (jid,))
        activity = self.p.activity = jobs.Activity(self.p, row)
        activity.finalizing = True
        self.assertEqual(jobs.jobs(self.p)[0]['actions'], [])
        for action in ('cancel', 'delete', 'pause'):
            self.assertIn('写入游戏目录', jobs.control_many(self.p, [jid], action)['skipped'][jid])
        activity.finalizing = False

        def scan(progress):
            with self.p.db() as db:
                db.execute('BEGIN IMMEDIATE')
                self.assertEqual(jobs.control_many(self.p, [jid], 'delete')['changed'], [jid])
                self.assertEqual(jobs.jobs(self.p)[0]['actions'], [])
                progress(current='检查中')

        with patch.object(self.p, 'scan', side_effect=scan):
            jobs.run_operation(self.p, row, activity)
        self.assertEqual(jobs.jobs(self.p), [])
        with self.p.db() as db:
            self.assertEqual(db.execute('SELECT state FROM jobs WHERE id=?', (jid,)).fetchone()[0], 'cancelled')

    def test_image_batch_skips_unsafe_output_and_retries_only_failure(self):
        from universal_translator.image_matte import ImageQualityError

        folder = self.src / 'UI'
        folder.mkdir()
        for name in ('a.png', 'b.png'):
            (folder / name).write_bytes(png('white'))
        self.p.scan()
        self.p.configure(
            {'image': {'model': 'fixture', 'address': 'http://localhost/v1', 'protocol': 'openai'}}
        )
        self.assertEqual(jobs.enqueue(self.p, {}), 2)
        jid = jobs.jobs(self.p)[0]['id']
        with patch(
            'universal_translator.project_ai.translate_image',
            side_effect=[ImageQualityError('译图超出单元'), png('red')],
        ):
            for _ in range(3):
                jobs.perform(self.p, jid)
        row = jobs.jobs(self.p)[0]
        self.assertEqual((row['state'], row['counts']), ('partial', {'failed': 1, 'done': 1}))
        with self.p.db() as db:
            db.execute("UPDATE work SET error='译图丢失了原图透明背景',remote='ended' WHERE state='failed'")
        jobs.control(self.p, jid, 'retry')
        with patch('universal_translator.project_ai.translate_image', return_value=png('blue')) as model:
            jobs.perform(self.p, jid)
            jobs.perform(self.p, jid)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(model.call_args.args[5], '')
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')

    def test_verified_release_fills_only_missing_current_entries(self):
        member = 'DATA/INTERFACE/PANEL.PNG'
        source, target = png('white'), png('red')
        index = SPF_ENTRY.pack(member.encode(), 0, len(source), 1)
        (self.src / 'BARY.SPF').write_bytes(source + index + struct.pack('<II128xI', len(index), 13, 123))
        (self.src / 'MAP_INFO.LDT').write_bytes(ldt('감옥', '지도'))
        self.p.scan()
        manual = self.p.page({'query': '감옥'})['rows'][0]
        self.p.edit({**manual, 'target': '人工'}, 'edit')
        self.p.edit({**manual, 'rev': manual['rev'] + 1}, 'approve')
        release = self.root / 'release'
        file = 'BARY/' + member
        out = release / 'images/patches' / file
        out.parent.mkdir(parents=True)
        report = release / 'images/image-patch-validation.json'

        def manifest(src, dst):
            report.write_text(
                json.dumps({'assets': [dict(file=file, sourceSha256=src, outputSha256=dst, size=[8, 8])]}),
                'utf8',
            )

        with closing(sqlite3.connect(release / 'workspace.sqlite3')) as db, db:
            db.executescript(
                'CREATE TABLE texts(source,translation);CREATE TABLE locations(id);CREATE TABLE glossary(source,translation);'
            )
            db.executemany('INSERT INTO texts VALUES (?,?)', [('감옥', '旧监狱'), ('지도', '地图')])
        out.write_bytes(target)
        manifest(digest(png('blue')), digest(target))
        self.assertIn('1 条译文、0 张译图', import_workspace(self.p, release))
        self.assertEqual(self.p.page({'status': 'approved'})['rows'][0]['target'], '人工')
        manifest(digest(source), digest(png('blue')))
        self.assertIn('0 张译图', import_workspace(self.p, release))
        manifest(digest(source), digest(target))
        self.assertIn('1 张译图', import_workspace(self.p, release))
        self.assertIn('0 张译图', import_workspace(self.p, release))
        row = self.p.page({'reader': 'png'})['rows'][0]
        self.assertEqual(
            (self.p.blob(row['target']).read_bytes(), row['status'], row['rev']), (target, 'draft', 1)
        )
        self.assertEqual(jobs.enqueue(self.p, {}), 0)
