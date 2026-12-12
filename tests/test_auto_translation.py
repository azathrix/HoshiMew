import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_workspace import ldt
from universal_translator import project_ai as ai, project_jobs as jobs
from universal_translator.project import Project
from universal_translator.workspace import Workspace


class AutoTranslation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'game'
        self.source.mkdir()
        self.shared = Workspace(self.root / 'app.sqlite3')
        self.keys = ai.Credentials(self.root / 'keys')

    def make(self, name='test', game='latale'):
        return Project.create(self.root / name, name, self.source, game, self.shared, self.keys)

    def test_prepare_reuses_approved_before_drafts_without_a_model(self):
        (self.source / 'MAP_INFO.LDT').write_bytes(ldt('지도', '지도', '지도', '마을', '감옥'))
        p = self.make()
        p.scan()
        rows = p.page({'query': '지도'})['rows']
        p.edit({**rows[0], 'target': '地图'}, 'edit')
        p.edit({**rows[0], 'rev': rows[0]['rev'] + 1}, 'approve')
        p.edit({**rows[1], 'target': '导览图'}, 'edit')
        old = self.root / 'source.sqlite3'
        with closing(sqlite3.connect(old)) as db, db:
            db.executescript(
                "CREATE TABLE texts(source,translation);CREATE TABLE locations(id);CREATE TABLE glossary(source,translation);INSERT INTO texts VALUES ('마을','村庄');"
            )
        jid = jobs.enqueue_operation(p, 'prepare', str(old))
        with p.db() as db:
            task = db.execute(
                'SELECT o.*,j.id FROM operations o JOIN jobs j ON o.job=j.id WHERE id=?', (jid,)
            ).fetchone()
        jobs.run_operation(p, task, jobs.Activity(p, task))
        record = jobs.jobs(p)[0]
        self.assertEqual(record['state'], 'done', record)
        self.assertEqual((record['progress']['texts'], record['progress']['memoryCount']), (1, 1))
        self.assertEqual(jobs.preview(p, {}), {'text': 1, 'image': 0})
        self.assertEqual(p.page({'query': '地图'})['total'], 2)
        self.assertEqual(p.page({'query': '导览图'})['total'], 1)

    def test_partial_response_retries_only_missing_row(self):
        (self.source / 'MAP_INFO.LDT').write_bytes(ldt('마을', '감옥', '지도'))
        p = self.make()
        p.configure({'text': {'model': 'fixture', 'address': 'http://localhost/v1'}})
        p.scan()
        jobs.enqueue(p, {})
        jid = jobs.jobs(p)[0]['id']
        calls = []

        def model(settings, key, body):
            calls.append(body['entries'])
            return {r['id']: '译名' for r in (body['entries'][:-1] if len(calls) == 1 else body['entries'])}

        with patch.object(ai, 'translate_text', side_effect=model):
            for _ in range(3):
                jobs.perform(p, jid)
        self.assertEqual(jobs.jobs(p)[0]['state'], 'done')
        self.assertEqual([len(rows) for rows in calls], [3, 1])
        self.assertEqual(calls[0][-1]['id'], calls[1][0]['id'])
        self.assertTrue(calls[1][0]['repair'])

    def test_manual_retranslation_can_replace_automatic_glossary_match(self):
        (self.source / 'MAP_INFO.LDT').write_bytes(ldt('지도'))
        p = self.make()
        p.configure({'text': {'model': 'fixture', 'address': 'http://localhost/v1'}})
        p.scan()
        p.save_term({'source': '지도', 'target': '地图'})
        entry = p.page({})['rows'][0]
        with patch.object(ai, 'translate_text', return_value={str(entry['id']): '导览图'}):
            for scope, expected in [({}, '地图'), ({'ids': [entry['id']]}, '导览图')]:
                self.assertEqual(jobs.enqueue(p, scope), 1)
                jid = jobs.jobs(p)[0]['id']
                jobs.perform(p, jid)
                jobs.perform(p, jid)
                self.assertEqual(p.page({})['rows'][0]['target'], expected)

    def test_context_and_character_budget(self):
        p = self.make(game='minecraft')
        directory = self.source / 'config/ftbquests/quests/chapters'
        directory.mkdir(parents=True)
        (directory / 'sample.snbt').write_text(
            '{id:"A" quests:[{id:"B" title:"Grow carrots" description:["'
            + 'a' * 250
            + '"]},{id:"C" title:"Other quest"}]}',
            'utf8',
        )
        p.scan()
        p.configure(
            {
                'textPolicy': dict(batchSize=40, charBudget=256, memory='fallback', guide='简洁'),
                'text': dict(model='test', address='http://localhost/v1'),
            }
        )
        jobs.enqueue(p, {})
        jid = jobs.jobs(p)[0]['id']
        requests = []

        def model(settings, key, batch):
            requests.append(batch)
            return {e['id']: '任务' for e in batch['entries']}

        with patch.object(ai, 'translate_text', side_effect=model):
            for _ in range(4):
                jobs.perform(p, jid)
        self.assertEqual([len(b['entries']) for b in requests], [1, 1, 1])
        self.assertTrue(any('Grow carrots' == r['source'] for r in requests[1]['referenceOnly']))
        self.assertEqual(requests[2]['referenceOnly'], [])
        self.assertTrue(all(b['style'] == '简洁' for b in requests))

    def test_cli_settings_and_new_project_default(self):
        p = self.make()
        p.configure(
            {
                'text': dict(engine='ollama-cli', model='fixture:latest', address='', key='unused'),
                'saveDefaults': True,
            }
        )
        info = json.loads(self.make('other').settings()['text'])
        self.assertEqual(info, dict(engine='ollama-cli', model='fixture:latest', address=''))

        def cli(argv, **kwargs):
            self.assertFalse(kwargs.get('shell'))
            self.assertTrue(kwargs['creationflags'] if hasattr(subprocess, 'CREATE_NO_WINDOW') else True)
            return subprocess.CompletedProcess(
                argv,
                0,
                'foo  123  3GB'
                if argv[-1] == 'list'
                else '{"batchId":"test","translations":[{"id":"1","translation":"村庄"}]}',
                '',
            )

        with (
            patch.object(ai.shutil, 'which', return_value='ollama.exe'),
            patch.object(ai.subprocess, 'run', side_effect=cli) as runner,
        ):
            result = ai.translate_text(
                info, '', dict(batchId='test', entries=[dict(id='1', source='Village')])
            )
            self.assertEqual(result['1'], '村庄')
            self.assertEqual(
                runner.call_args.args[0],
                ['ollama.exe', 'run', '--format', 'json', '--hidethinking', 'fixture:latest'],
            )
            self.assertIn('Village', runner.call_args.kwargs['input'])
