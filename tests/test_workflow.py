import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from test_model_center import translated
from test_workspace import ldt
from universal_translator import model_center, workflow
from universal_translator import project_ai as ai
from universal_translator import project_jobs as jobs
from universal_translator.project import Project
from universal_translator.workspace import Workspace


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game = self.root / 'game'
        self.game.mkdir()
        self.source = self.game / 'MAP_INFO.LDT'
        self.source.write_bytes(ldt('마을', '도시', '공원', '동굴'))
        self.shared = Workspace(self.root / 'data.db')
        self.keys = ai.Credentials(self.root / 'keys')
        self.p = Project.create(self.root / 'project', 'test', self.game, 'latale', self.shared, self.keys)
        self.p.configure({'text': {'address': 'https://first.invalid/v1', 'model': 'model-A'}})
        self.post = self.enterContext(
            patch.object(ai, '_request', side_effect=lambda url, data, *args: translated(data, '译名'))
        )

    def execute(self, jid):
        with self.p.db() as db:
            row = db.execute(
                "SELECT o.*,j.id FROM operations o JOIN jobs j ON j.id=o.job WHERE j.id=? AND j.state='queued'",
                (jid,),
            ).fetchone()
            self.assertIsNotNone(row)
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (jid,))
        self.p.activity = jobs.Activity(self.p, row)
        jobs.run_operation(self.p, row, self.p.activity)
        return workflow.report(self.p, jid)

    def begin(self, **options):
        jid = workflow.start(self.p)
        self.assertEqual(workflow.start(self.p), jid)
        paused = self.execute(jid)
        self.assertEqual(paused['state'], 'paused', paused)
        self.assertNotIn('resume', paused['actions'])
        with self.assertRaisesRegex(ValueError, '确认'):
            jobs.control(self.p, jid, 'resume')
        data = workflow.preview(self.p, jid)
        self.post.assert_not_called()
        plan = {'id': jid, 'kinds': ['text'], 'build': True, 'remember': True, **data, **options}
        workflow.confirm(self.p, plan)
        with self.assertRaises(ValueError):
            workflow.confirm(self.p, plan)
        return jid

    def test_ldt_newlines_representations_and_dropped_line(self):
        self.source.write_bytes(ldt(r'첫 줄\n둘째', r'셋째\n\n 넷째 %s'))
        calls = []

        def answer(url, data, *args):
            entries = json.loads(data['messages'][1]['content'])['entries']
            calls.append([row['source'] for row in entries])
            reply = translated(data, '译文')
            message = reply['choices'][0]['message']
            body = json.loads(message['content'])
            targets = ['第一行\n第二行', '第三行第四行 %s'] if len(calls) == 1 else ['第三行', '第四行 %s']
            for item, value in zip(body['translations'], targets, strict=True):
                item['translation'] = value
            message['content'] = json.dumps(body)
            return reply

        self.post.side_effect = answer
        result = self.execute(self.begin())
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(calls[1:], [['셋째', '넷째 %s']])
        self.assertEqual(result['usage']['processed'], 2)
        rows = self.p.page({})['rows']
        self.assertEqual({r['target'] for r in rows}, {r'第一行\n第二行', r'第三行\n\n 第四行 %s'})

    def test_ldt_line_repair_does_not_bypass_placeholder_validation(self):
        self.source.write_bytes(ldt(r'첫 줄 %s\n둘째'))
        result = self.execute(self.begin())
        self.assertIn(result['state'], ('partial', 'failed'))
        self.assertEqual(self.post.call_count, 2)
        self.assertFalse(self.p.page({})['rows'][0]['target'])

    def test_term_candidates_respect_project_vocabulary(self):
        self.source.write_bytes(ldt('던전탐사'))
        self.p.save_term({'source': '던전', 'target': '副本'})
        self.p.save_term({'source': '탐', 'target': '塔姆'})
        supplied = []

        def answer(url, data, *args):
            batch = json.loads(data['messages'][1]['content'])
            supplied.append(batch['glossary'])
            return translated(data, '地下城探索' if len(supplied) == 1 else '副本探索')

        self.post.side_effect = answer
        result = self.execute(self.begin(terms=True))
        self.assertEqual(result['state'], 'done')
        self.assertEqual(supplied, [[{'source': '던전', 'translation': '副本'}]] * 2)
        self.assertEqual(self.p.page({})['rows'][0]['target'], '副本探索')
        self.assertEqual(result['progress']['found'], 0)

    def test_pending_proof_resumes_without_another_translation_and_checks_markers(self):
        self.source.write_bytes(ldt('마을 %s','도시 %s'))
        seen=[]
        def respond(url,data,*args):
            batch=json.loads(data['messages'][1]['content'])
            proofreading='draft' in batch['entries'][0]
            seen.append(proofreading)
            if len(seen)==2:
                raise ValueError('离线')
            return translated(data, '丢失标记' if proofreading else '城镇 %s')
        self.post.side_effect=respond
        jid=self.begin(proof=True)
        self.assertEqual(self.execute(jid)['state'],'failed')
        self.p=Project(self.p.root,self.shared,self.keys)
        jobs.control(self.p,jid,'retry')
        report=self.execute(jid)
        self.assertEqual(seen,[False,True,True])
        self.assertEqual(report['proof']['rejected'],2)
        self.assertEqual(report['results'],{'done':2})
        self.assertEqual(self.p.page({})['rows'][0]['target'],'城镇 %s')

    def test_oversized_request_lowers_remaining_workflow_batches(self):
        self.source.write_bytes(ldt('안녕하세요','하나','둘','셋','봄빛','여름밤','가을날','겨울눈'))
        self.p.configure({'textPolicy': {'batchSize':4,'charBudget':256,'memory':'approved'}})
        seen = []

        def respond(url, data, *args):
            entries = json.loads(data['messages'][1]['content'])['entries']
            seen.append(len(entries))
            if len(entries) > 2:
                raise ai.RequestTooLarge('413')
            return translated(data, '译名')

        self.post.side_effect = respond
        result = self.execute(self.begin())
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(seen, [4, 2, 2, 2, 2])

    def test_oversized_proof_splits_without_translating_twice(self):
        requests = []

        def respond(url, data, *args):
            entries = json.loads(data['messages'][1]['content'])['entries']
            proof = 'draft' in entries[0]
            requests.append((proof, len(entries)))
            if proof and len(entries) > 2:
                raise ai.RequestTooLarge('413')
            return translated(data, '译名')

        self.post.side_effect = respond
        result = self.execute(self.begin(proof=True))
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(requests, [(False, 4), (True, 4), (True, 2), (True, 2)])

    def test_only_incomplete_review_rows_are_requested_again(self):
        self.source.write_bytes(ldt('마을', '도시'))
        seen = []

        def respond(url, data, *args):
            items = json.loads(data['messages'][1]['content'])['entries']
            seen.append(('draft' in items[0], [item['id'] for item in items]))
            answer = translated(data, '城镇')
            if len(seen) == 2:
                msg = answer['choices'][0]['message']
                payload = json.loads(msg['content'])
                payload['translations'].pop()
                msg['content'] = json.dumps(payload)
            return answer

        self.post.side_effect = respond
        report = self.execute(self.begin(proof=True))
        self.assertEqual(report['results'], {'done': 2})
        ids = seen[0][1]
        self.assertEqual(seen, [(False, ids), (True, ids), (True, ids[1:])])

    def test_estimate_refresh_only_unchanged_drafts_and_reconnect(self):
        self.p.configure({'textPolicy': {'batchSize':2,'charBudget':256,'memory':'approved'}})
        model_center.set_policy(self.p,{'retries':0})
        first=True
        def respond(url,data,*args):
            nonlocal first
            if first:
                first=False
                raise ai.TemporaryModelError('offline')
            return translated(data,'译名')
        self.post.side_effect=respond
        with patch.object(model_center.Session,'sleep') as sleep:
            report=self.execute(self.begin(reconnect=True))
            self.assertEqual(report['state'],'done')
            sleep.assert_called_once_with(15)
        a,b,c,d=self.p.page({})['rows']
        self.p.edit(a,'approve')
        self.p.edit({**b,'target':'人工'},'edit')
        self.p.save_term({'source':c['source'],'target':'术语'})
        jid=workflow.start(self.p,True)
        self.execute(jid)
        preview=workflow.preview(self.p,jid)
        self.assertEqual(preview['affected'],1)
        self.assertEqual(preview['estimate']['covered'],4)
        workflow.confirm(self.p,{**preview,'id':jid,'refresh':True,'kinds':['text']})
        report=self.execute(jid)
        self.assertEqual(report['results'],{'done':1})
        targets={r['source']:r['target'] for r in self.p.page({})['rows']}
        self.assertEqual(targets[b['source']],'人工')
        self.assertEqual(targets[c['source']],'术语')
        self.assertEqual(targets[d['source']],'译名')
        self.p.configure({'text':{'address':'https://first.invalid/v1','model':'other'}})
        jid=workflow.start(self.p,True)
        self.execute(jid)
        self.assertEqual(workflow.preview(self.p,jid)['affected'],2)

    def test_latale_build_and_unchanged_rerun(self):
        raw = self.source.read_bytes()
        jid = self.begin(terms=True)
        row = self.execute(jid)
        self.assertEqual(row['state'], 'done', row)
        self.assertEqual(row['results'], {'done': 4})
        self.assertGreater(row['progress']['found'], 0)
        self.assertEqual(row['usage']['calls'], 2)
        self.assertTrue((Path(row['progress']['output']) / 'MAP_INFO.LDT').is_file())
        self.assertEqual(self.source.read_bytes(), raw)
        self.p = Project(self.p.root, self.shared, self.keys)
        repeated = self.execute(workflow.start(self.p))
        self.assertEqual(repeated['state'], 'done', repeated)
        self.assertEqual(repeated['results'], {})
        self.assertEqual(self.post.call_count, 2)
        self.source.write_bytes(ldt(*['새로운' + str(i) for i in range(8)]))
        expanded = self.execute(workflow.start(self.p))
        self.assertEqual(expanded['state'], 'paused')
        self.assertTrue(expanded['progress']['expandedScope'])
        self.assertEqual(self.post.call_count, 2)

    def test_minecraft_archive_and_model_change_needs_confirmation(self):
        self.source.unlink()
        lang = self.game / 'kubejs/assets/test/lang'
        lang.mkdir(parents=True)
        (lang / 'en_us.json').write_text('{"item.a":"Peach","item.b":"Onion"}')
        (lang / 'zh_cn.json').write_text('{"item.a":"桃"}', encoding='utf8')
        self.p = Project.create(self.root / 'mc', 'test', self.game, 'minecraft', self.shared, self.keys)
        self.p.configure({'text': {'address': 'https://first.invalid/v1', 'model': 'model-A'}})
        row = self.execute(self.begin())
        self.assertEqual(row['state'], 'done', row)
        self.assertEqual(row['results'], {'done': 1})
        with ZipFile(Path(row['progress']['output']) / 'resourcepacks/localization-zh_cn.zip') as archive:
            self.assertEqual(json.loads(archive.read('assets/test/lang/zh_cn.json'))['item.b'], '译名')
        self.p.configure({'text': {'address': 'https://second.invalid/v1', 'model': 'model-B'}})
        waiting = self.execute(workflow.start(self.p))
        self.assertEqual(waiting['progress']['step'], 'confirm')
        self.assertEqual(self.post.call_count, 1)

    def test_paid_batch_pause_and_retry_budget(self):
        self.p.configure({'textPolicy': {'batchSize': 2, 'charBudget': 256, 'memory': 'approved'}})
        model_center.set_policy(self.p, {'budget': 1, 'textPrice': 1})
        jid = self.begin()

        def pause(url, data, *a):
            jobs.control(self.p, jid, 'pause')
            return translated(data, '已保存')

        self.post.side_effect = pause
        paused = self.execute(jid)
        self.assertEqual(paused['state'], 'paused', paused)
        self.assertEqual(paused['results'], {'done': 2, 'pending': 2})
        self.p = Project(self.p.root, self.shared, self.keys)
        self.post.side_effect = lambda url, data, *a: translated(data, '下批')
        jobs.control(self.p, jid, 'resume')
        blocked = self.execute(jid)
        self.assertEqual(blocked['state'], 'partial', blocked)
        self.assertIn('上限', blocked['error'])
        self.assertEqual(len(blocked['issues']), 2)
        self.assertNotIn('output', blocked['progress'])
        model_center.set_policy(self.p, {'budget': 2, 'textPrice': 1})
        jobs.control(self.p, jid, 'retry')
        result = self.execute(jid)
        self.assertEqual(result['state'], 'done', result)
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(result['usage']['cost'], 2000000)
        self.assertEqual([r['target'] for r in self.p.page({})['rows']], ['已保存'] * 2 + ['下批'] * 2)

    def test_service_error_and_restart_keep_pending_work(self):
        self.p.configure({'textPolicy': {'batchSize': 2, 'charBudget': 256, 'memory': 'approved'}})
        jid = self.begin()
        self.post.side_effect = ValueError('HTTP 401')
        row = self.execute(jid)
        self.assertEqual(row['state'], 'failed')
        self.assertEqual(row['results'], {'pending': 2, 'failed': 2})
        self.assertEqual(workflow.start(self.p), jid)
        self.assertEqual(self.post.call_count, 1)
        self.post.side_effect = lambda url, data, *args: translated(data, '测试')
        jobs.control(self.p, jid, 'retry')
        row = self.execute(jid)
        self.assertEqual(row['state'], 'done', row)
        self.assertEqual(row['results'], {'done': 4})

    def test_confirmation_cannot_use_stale_settings_or_scope(self):
        jid = workflow.start(self.p)
        self.execute(jid)
        plan = dict(workflow.preview(self.p, jid), id=jid, kinds=['text'], build=True)
        plan['counts']['text'] = 1
        with self.assertRaisesRegex(ValueError, '数量增加'):
            workflow.confirm(self.p, plan)
        self.p.configure({'text': {'address': 'https://second.invalid/v1', 'model': 'model-B'}})
        with self.assertRaisesRegex(ValueError, '配置发生变化'):
            workflow.confirm(self.p, plan)
        self.assertEqual(workflow.report(self.p, jid)['results'], {})
        self.post.assert_not_called()

    def test_cancel_inflight_does_not_publish(self):
        jid = self.begin()

        def stop(url, data, *a):
            jobs.control(self.p, jid, 'cancel')
            return translated(data, '过期结果')

        self.post.side_effect = stop
        row = self.execute(jid)
        self.assertEqual(row['state'], 'cancelled', row)
        self.assertEqual(self.p.overview()['counts'], {'missing': 4})
        self.assertEqual(jobs.preview(self.p, {})['text'], 4)

    def test_strict_project_does_not_build_unapproved_drafts(self):
        self.p.configure({'review': 'required'})
        row = self.execute(self.begin())
        self.assertEqual(row['state'], 'done', row)
        self.assertNotIn('output', row['progress'])
        self.assertEqual(row['progress']['excluded'], 4)
        self.assertIn('校对', row['progress']['buildNote'])
