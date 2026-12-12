import json
import sqlite3
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

from PIL import Image
from universal_translator import picture_regions, project_ai as ai, project_jobs as jobs
from universal_translator.project import Project
from universal_translator import project_apply
from universal_translator.project_apply import deploy
from universal_translator.project_build import build
from universal_translator.project_exchange import BUNDLE, export_results
from universal_translator.project_import import import_workspace, resolve_source
from universal_translator.workspace import Workspace


class DeliveryTasks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.game = self.root / 'game'
        self.chapter = self.game / 'config/ftbquests/quests/chapters/intro.snbt'
        self.chapter.parent.mkdir(parents=True)
        self.original = b'{id:"ABC" quests:[{id:"123" title:"Make dinner"}]}'
        self.chapter.write_bytes(self.original)
        image = self.game / 'assets/farm/textures/gui/guide.png'
        image.parent.mkdir(parents=True)
        Image.new('RGBA', (16, 8), 'green').save(image)
        self.shared = Workspace(self.root / 'shared.sqlite3')
        self.p = self.project('one')

    def project(self, name):
        return Project.create(
            self.root / name, name, self.game, 'minecraft', self.shared, ai.Credentials(self.root / 'keys')
        )

    def activity(self, p, kind):
        jid = jobs.enqueue_operation(p, kind)
        with p.db() as db:
            row = db.execute(
                'SELECT o.*,j.id FROM operations o JOIN jobs j ON j.id=o.job WHERE j.id=?', (jid,)
            ).fetchone()
        return jobs.Activity(p, row)

    def translate(self):
        self.p.scan()
        chapter = self.p.page({'reader': 'ftb'})['rows'][0]
        self.p.edit({**chapter, 'target': '做晚饭'}, 'edit')
        pic = self.p.page({'reader': 'png'})['rows'][0]
        picture_regions.add(self.p, {**pic, 'rect': [0, 0, 6, 5]})
        buf = BytesIO()
        Image.new('RGBA', (6, 5), 'yellow').save(buf, 'PNG')
        with self.p.db() as db:
            db.execute(
                "UPDATE entries SET target=?,status='draft' WHERE slot LIKE 'region/%'",
                (self.p.put(buf.getvalue()),),
            )
        return chapter

    def test_apply_rescan_rebuild_restore_and_external_change(self):
        chapter = self.translate()
        build(self.p)
        output = Path(self.p.last_output)
        pack = self.game / 'resourcepacks/localization-zh_cn.zip'
        self.assertFalse(pack.exists())
        deploy(self.p, self.game, output)
        self.assertTrue(pack.is_file())
        self.assertIn('做晚饭', self.chapter.read_text('utf8'))
        self.p.scan()
        self.assertEqual(self.p.page({'reader': 'ftb'})['rows'][0]['source'], chapter['source'])
        build(self.p)
        deploy(self.p, self.game, Path(self.p.last_output))
        installed = self.chapter.read_bytes()
        self.chapter.write_bytes(b'external edit')
        with self.assertRaisesRegex(ValueError, '外更改'):
            deploy(self.p, self.game)
        self.assertEqual(self.chapter.read_bytes(), b'external edit')
        self.chapter.write_bytes(installed)
        deploy(self.p, self.game)
        self.assertEqual(self.chapter.read_bytes(), self.original)
        self.assertFalse(pack.exists())

    def test_interrupted_install_can_restore_or_resume(self):
        self.translate()
        build(self.p)
        output = Path(self.p.last_output)
        pack = self.game / 'resourcepacks/localization-zh_cn.zip'
        actual_place = project_apply.place

        def stop_at_pack(destination, source, expected):
            if destination == pack:
                raise PermissionError('locked fixture')
            actual_place(destination, source, expected)

        for resume in (False, True):
            with patch.object(project_apply, 'place', side_effect=stop_at_pack):
                with self.assertRaisesRegex(ValueError, '可重试或还原'):
                    deploy(self.p, self.game, output)
            self.assertIn('做晚饭', self.chapter.read_text('utf8'))
            self.assertFalse(pack.exists())
            if resume:
                deploy(self.p, self.game, output)
                self.assertTrue(pack.is_file())
            deploy(self.p, self.game)
            self.assertFalse(pack.exists())
            self.assertEqual(self.chapter.read_bytes(), self.original)

    def test_async_resume_polls_with_saved_id_when_result_omits_id(self):
        sample = BytesIO()
        Image.new('RGB', (8, 8), 'blue').save(sample, 'PNG')
        checkpoints, stages = [], []

        def result(url, **kwargs):
            self.assertEqual(url, 'http://model/result?id=saved')
            return {'status': 'succeeded', 'results': []}

        with patch.object(ai, 'request', side_effect=result), patch.object(ai.time, 'sleep'):
            with self.assertRaisesRegex(ValueError, '缺少图片结果'):
                ai.translate_image(
                    {'address': 'http://model', 'protocol': 'grsai', 'model': 'sample'},
                    '',
                    sample.getvalue(),
                    '按钮',
                    [],
                    'saved',
                    checkpoints.append,
                    lambda: False,
                    stages.append,
                )
        self.assertEqual(checkpoints, [])
        self.assertTrue(any('续查' in stage for stage in stages))

    def test_export_and_import_text_region_and_terms(self):
        self.translate()
        self.p.save_term({'source': 'Carrot', 'target': '胡萝卜'})
        activity = self.activity(self.p, 'export')
        export_results(self.p, self.root / 'exports', activity)
        db = Path(activity.progress['output']) / BUNDLE
        second = self.project('two')
        second.scan()
        self.assertTrue(resolve_source(second, db.parent)['bundle'])
        result = import_workspace(second, db, self.activity(second, 'import'))
        self.assertIn('1 条译文、1 张译图', result)
        self.assertEqual(second.page({'reader': 'ftb'})['rows'][0]['target'], '做晚饭')
        self.assertTrue(any(t['source'] == 'Carrot' for t in second.terms()))
        build(second)
        self.assertTrue((Path(second.last_output) / 'resourcepacks/localization-zh_cn.zip').is_file())

    def test_restart_checks_running_tasks_outside_visible_history(self):
        from universal_translator.editor import Editor

        editor = Editor(self.shared)
        editor.p = self.p
        with self.p.db() as db:
            db.execute("INSERT INTO jobs(name,state) VALUES ('old','running')")
            db.executemany("INSERT INTO jobs(name,state) VALUES (?, 'done')", [(str(n),) for n in range(54)])
        with self.assertRaisesRegex(ValueError, '暂停'):
            editor.dispatch('POST', 'check-restart', {})
        with self.p.db() as db:
            db.execute("UPDATE jobs SET state='paused' WHERE name='old'")
        self.assertTrue(editor.dispatch('POST', 'check-restart', {})['ok'])

    def test_filtered_history_matches_before_limit_and_archives_only_finished(self):
        with self.p.db() as db:
            db.execute("INSERT INTO jobs(name,state) VALUES ('retry','failed')")
            db.executemany("INSERT INTO jobs(name,state) VALUES (?, 'done')", [(str(n),) for n in range(54)])
        self.assertEqual([r['name'] for r in jobs.jobs(self.p, 'failed')], ['retry'])
        self.assertEqual(jobs.archive(self.p, ''), 54)
        self.assertEqual([r['name'] for r in jobs.jobs(self.p)], ['retry'])
        with self.assertRaises(ValueError):
            jobs.archive(self.p, 'failed')

    def test_release_selection_requires_one_matching_hash(self):
        p = Project.create(self.root / 'la', 'la', self.game, 'latale', self.shared, self.p.credentials)
        with p.db() as db:
            db.execute("INSERT INTO containers VALUES ('ROWID.SPF','','verified')")
        data = self.root / 'data'
        for name, sha in [('early', 'other'), ('current', 'verified')]:
            version = data / 'releases' / name
            version.mkdir(parents=True)
            (version / 'source-verification.json').write_text(json.dumps({'encryptedSha256': sha}))
            with closing(sqlite3.connect(version / 'workspace.sqlite3')) as db:
                db.execute('CREATE TABLE texts(test)')
        (data / 'workspace.sqlite3').touch()
        self.assertEqual(Path(resolve_source(p, data)['path']).name, 'current')
        (data / 'releases/early/source-verification.json').write_text('{"encryptedSha256":"verified"}')
        with self.assertRaisesRegex(ValueError, '唯一匹配'):
            resolve_source(p, data)
        self.assertEqual(
            resolve_source(p, data / 'workspace.sqlite3')['database'], str(data / 'workspace.sqlite3')
        )

    def test_model_discovery_uses_api_root_and_current_credentials(self):
        result = {'data': [{'id': 'b'}, {'id': 'a'}, {'id': 'b'}]}
        with patch.object(ai, 'request', return_value=result) as request:
            models = ai.list_models({'address': 'http://localhost/v1/chat/completions'}, 'test-key')
        self.assertEqual(models, ['a', 'b'])
        request.assert_called_once_with('http://localhost/v1/models', key='test-key')
