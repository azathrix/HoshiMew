import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workspace import ldt
from universal_translator import model_center as center
from universal_translator import project_ai as ai
from universal_translator import project_jobs as jobs
from universal_translator.project import Project
from universal_translator.workspace import Workspace


def translated(data, value):
    body = json.loads(data['messages'][1]['content'])
    return {
        'usage': {'total_tokens': 15},
        'choices': [
            {
                'message': {
                    'content': json.dumps(
                        {
                            'batchId': body['batchId'],
                            'translations': [
                                {'id': row['id'], 'translation': value} for row in body['entries']
                            ],
                        }
                    )
                }
            }
        ],
    }


class CenterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        src = self.root / 'src'
        src.mkdir()
        (src / 'MAP_INFO.LDT').write_bytes(ldt('마을', '보물상자', '동굴', '절벽'))
        self.p = Project.create(
            self.root / 'project',
            'test',
            src,
            'latale',
            Workspace(self.root / 'data.db'),
            ai.Credentials(self.root / 'keys'),
        )
        self.p.configure({'text': {'address': 'https://first.invalid/v1', 'model': 'model-A'}})
        self.p.scan()

    def preset(self, name, engine='openai'):
        return center.save_model(
            self.p, {'name': name, 'model': name, 'address': 'https://second.invalid/v1', 'engine': engine}
        )['id']

    def submit(self):
        jobs.enqueue(self.p, {})
        jid = jobs.jobs(self.p)[0]['id']
        for _ in range(6):
            if jobs.jobs(self.p)[0]['state'] in ('done', 'failed', 'partial'):
                break
            jobs.perform(self.p, jid)
        return jobs.jobs(self.p)[0]

    def test_text_cli_batch_and_review_are_billed_and_receive_no_http_key(self):
        from universal_translator import text_cli
        proof = self.preset('default', 'opencode-cli')
        self.p.configure({'text': {'engine': 'codex-cli', 'model': 'default'}})
        center.set_policy(self.p, {'roles': {'proof': proof}, 'textPrice': 0.25})
        calls = []

        def invoke(engine, args, prompt, timeout):
            calls.append(engine)
            self.assertNotIn('마을', args)
            batch = json.loads(prompt.splitlines()[-1])
            answer = json.dumps({'batchId': batch['batchId'], 'translations': [
                {'id': row['id'], 'translation': '村庄'} for row in batch['entries']
            ]})
            if engine == 'codex-cli':
                self.assertIn('read-only', args)
                self.assertIn('--ephemeral', args)
                self.assertEqual(args[-1], '-')
                return answer
            self.assertIn('--pure', args)
            self.assertEqual(args[args.index('--title') + 1], 'HoshiMew')
            return json.dumps({'type': 'text', 'part': {'text': answer}})

        with patch.object(text_cli, 'invoke', side_effect=invoke), patch.object(ai, '_request', side_effect=AssertionError):
            row = self.submit()
        self.assertEqual(row['state'], 'done', row['error'])
        self.assertEqual(calls, ['codex-cli', 'opencode-cli'])
        self.assertEqual(row['usage']['cost'], 500000)

    def test_text_failover_review_and_cost(self):
        center.set_policy(
            self.p,
            {
                'roles': {'fallback': self.preset('backup'), 'proof': self.preset('review')},
                'prompts': {'proof': '检查用词'},
                'retries': 0,
                'textPrice': 0.1,
            },
        )
        self.p.credentials.session[('text', 'https://first.invalid/v1')] = 'primary'
        self.p.credentials.session[('text', 'https://second.invalid/v1')] = 'secondary'
        calls = []

        def fake(url, data, key, media, binary):
            calls.append(data['model'])
            if 'first.' in url:
                self.assertEqual(key, 'primary')
                raise ai.TemporaryModelError('暂时离线')
            self.assertEqual(key, 'secondary')
            if data['model'] == 'review':
                self.assertIn('检查用词', data['messages'][0]['content'])
                self.assertIn('draft', data['messages'][1]['content'])
            return translated(data, '译名')

        with patch.object(ai, '_request', side_effect=fake):
            result = self.submit()
        self.assertEqual(result['state'], 'done')
        self.assertEqual(calls, ['model-A', 'backup', 'review'])
        self.assertEqual(result['usage']['cost'], 300000)
        self.assertEqual(result['usage']['tokens'], 30)
        self.assertEqual(result['usage']['fallbacks'], 1)
        self.assertNotIn('secondary', json.dumps(center.summary(self.p)))

    def test_parallel_limits_preserve_successful_subsets_on_budget_stop(self):
        center.set_policy(self.p, {'parallel': 2, 'budget': 0.1, 'textPrice': 0.1})
        with patch.object(ai, '_request', side_effect=lambda url, data, *a: translated(data, '译名')) as post:
            row = self.submit()
            self.assertEqual(post.call_count, 1)
            self.assertEqual(row['state'], 'partial')
            self.assertEqual(row['counts']['done'], 2)
            self.assertIn('上限', row['error'])
            center.set_policy(self.p, {'parallel': 1, 'budget': 0.2, 'textPrice': 0.1})
            jobs.control(self.p, row['id'], 'retry')
            jobs.perform(self.p, row['id'])
            jobs.perform(self.p, row['id'])
            self.assertEqual(post.call_count, 2)
            self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')
            self.assertEqual(center.summary(self.p)['totals']['cost'], 200000)

    def test_parallel_requests_have_independent_protocol_and_context(self):
        center.set_policy(self.p, {'parallel': 2})
        sync = threading.Barrier(2)
        ids = set()

        def fake(url, data, *args):
            ids.add(json.loads(data['messages'][1]['content'])['batchId'])
            sync.wait(timeout=5)
            return translated(data, '已翻译')

        with patch.object(ai, '_request', side_effect=fake):
            row = self.submit()
        self.assertEqual(len(ids), 2)
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['usage']['unpriced'], 2)

    def test_role_specific_vision_keys_and_image_requests_are_not_retried(self):
        center.set_policy(
            self.p, {'roles': {'vision': self.preset('look'), 'verify': self.preset('check')}, 'retries': 2}
        )
        jid = jobs.enqueue_operation(self.p, 'terms')
        self.p.credentials.session[('text', 'https://second.invalid/v1')] = 'vision-secret'
        with (
            center.session(self.p, jid, self.p.settings()),
            patch.object(ai, '_request', return_value={}) as send,
        ):
            for task, expected in [('vision', 'look'), ('verify', 'check')]:
                with center.role(task):
                    ai.request(
                        'https://first.invalid/v1/chat/completions',
                        {'messages': [{'content': []}], 'model': 'original'},
                        'original',
                    )
                    self.assertEqual(send.call_args.args[1]['model'], expected)
                    self.assertEqual(send.call_args.args[2], 'vision-secret')
            send.side_effect = ai.TemporaryModelError('断线')
            with self.assertRaises(ai.TemporaryModelError):
                ai.request('https://first.invalid/generate', {'model': 'image'})
            self.assertEqual(send.call_count, 3)
        self.assertEqual(center.summary(self.p)['totals']['images'], 1)

    def test_manual_provider_changes_detach_stale_role_bindings(self):
        center.set_policy(
            self.p, {'roles': {'text': self.preset('main'), 'image': self.preset('pic', 'edit')}}
        )
        cfg = self.p.settings()
        text = json.loads(cfg['text'])
        image = json.loads(cfg['image'])
        self.p.configure({'text': text, 'image': image | {'smart': True}})
        self.assertEqual(set(center.policy(self.p.settings())['roles']), {'text', 'image'})
        self.p.configure({'text': text | {'engine': 'lmstudio'}, 'image': image | {'protocol': 'grsai'}})
        self.assertEqual(center.policy(self.p.settings())['roles'], {})

    def test_cli_and_separate_vision_role_in_preview_and_queue(self):
        from PIL import Image
        from universal_translator import image_pipeline
        from universal_translator.picture_regions import encode

        path = self.root / 'src/DATA/INTERFACE/BTN.png'
        path.parent.mkdir(parents=True)
        path.write_bytes(encode(Image.new('RGBA', (80, 48), 'blue')))
        self.p.scan()
        center.set_policy(
            self.p,
            {
                'roles': {
                    'text': self.preset('local', 'ollama-cli'),
                    'image': self.preset('draw', 'edit'),
                    'vision': self.preset('eyes'),
                }
            },
        )
        cfg = self.p.settings()
        image = json.loads(cfg['image'])
        self.assertTrue(image_pipeline.enabled(cfg, image))
        self.assertFalse(image_pipeline.enabled(cfg, image | {'smart': False}))
        self.p.credentials.session[('text', 'https://second.invalid/v1')] = 'eyes-only'
        with self.p.db() as db:
            entry = dict(db.execute("SELECT id,rev FROM entries WHERE slot='image'").fetchone())

        def respond(url, data, key, *args):
            self.assertEqual(data['model'], 'eyes')
            self.assertEqual(key, 'eyes-only')
            self.assertEqual(url, 'https://second.invalid/v1/chat/completions')
            return {'choices': [{'message': {'content': '{"kind":"none","labels":[]}'}}]}

        with patch.object(ai, '_request', side_effect=respond) as model:
            result = ai.diagnose(
                self.p,
                {
                    'test': 'translate',
                    'kind': 'image',
                    'entry': entry,
                    'config': image | {'key': 'drawing-secret'},
                    'text': json.loads(cfg['text']),
                },
            )
            self.assertIn('跳过', result['quality'])
            self.assertEqual(center.summary(self.p)['usage'], [])
            jobs.enqueue(self.p, {'kinds': ['image']})
            jid = jobs.jobs(self.p)[0]['id']
            jobs.perform(self.p, jid)
            jobs.perform(self.p, jid)
            self.assertEqual(model.call_count, 4)
        self.assertEqual(center.summary(self.p)['totals']['calls'], 2)
        self.assertEqual(self.p.page({'status': 'no_text'})['total'], 1)

    def test_resume_term_extraction_does_not_resend_screened_words(self):
        (self.root / 'src/MAP_INFO.LDT').write_bytes(ldt(*['도시' + str(i) for i in range(48)]))
        self.p.scan()
        seen = []

        def step(jid, pause):
            with self.p.db() as db:
                row = db.execute(
                    'SELECT o.*,j.id FROM operations o JOIN jobs j ON j.id=o.job WHERE j.id=?', (jid,)
                ).fetchone()
                db.execute("UPDATE jobs SET state='running' WHERE id=?", (jid,))
            activity = jobs.Activity(self.p, row)

            def fake(url, data, *args):
                batch = json.loads(data['messages'][1]['content'])
                seen.extend(r['source'] for r in batch['entries'])
                if pause:
                    activity.request = 'paused'
                return translated(data, '')

            with patch.object(ai, '_request', side_effect=fake):
                jobs.run_operation(self.p, row, activity)
            return jobs.jobs(self.p, jid=jid)[0]

        jid = jobs.enqueue_operation(self.p, 'terms')
        paused = step(jid, True)
        self.assertEqual(paused['state'], 'paused')
        self.assertEqual(paused['counts']['done'], 32)
        self.assertNotIn('sample', paused['progress'])
        jobs.control(self.p, jid, 'resume')
        self.assertEqual(step(jid, False)['state'], 'done')
        self.assertEqual(len(seen), 48)
        self.assertEqual(len(set(seen)), 48)
        self.assertEqual(step(jobs.enqueue_operation(self.p, 'terms'), False)['total'], 0)
        self.assertFalse(center.summary(self.p)['candidates'])

    def test_extracted_candidates_need_acceptance_and_preserve_existing_terms(self):
        jid = jobs.enqueue_operation(self.p, 'terms')
        with self.p.db() as db:
            row = db.execute(
                'SELECT o.*,j.id FROM operations o JOIN jobs j ON j.id=o.job WHERE j.id=?', (jid,)
            ).fetchone()
        with patch.object(ai, '_request', side_effect=lambda url, data, *a: translated(data, '测试词')):
            jobs.run_operation(self.p, row, jobs.Activity(self.p, row))
        words = center.summary(self.p)['candidates']
        self.assertTrue(words)
        name = words[0]['source']
        self.p.save_term({'source': name, 'target': '已确认'})
        self.assertEqual(center.accept_terms(self.p, [name])['saved'], 0)
        self.assertEqual(self.p.terms(name)[0]['target'], '已确认')
