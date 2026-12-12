import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workspace import ldt
from universal_translator import auto_translate, model_center, project_ai as ai, project_jobs as jobs
from universal_translator.project import Project
from universal_translator.text_batches import TermIndex
from universal_translator.workspace import Workspace


class TextEfficiency(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = self.root / 'game'
        self.game.mkdir()

    def make(self, *words):
        if words:
            (self.game / 'MAP_INFO.LDT').write_bytes(ldt(*words))
        p = Project.create(
            self.root / 'project',
            'test',
            self.game,
            'latale' if words else 'minecraft',
            Workspace(self.root / 'app.db'),
            ai.Credentials(self.root / 'keys'),
        )
        p.configure({'text': {'model': 'fixture', 'address': 'http://localhost/v1'}})
        p.scan()
        return p

    def run_job(self, p, ids=None):
        jobs.enqueue(p, {'ids': ids} if ids else {})
        return self.finish(p)

    def finish(self, p):
        for _ in range(12):
            job = jobs.jobs(p)[0]
            if job['state'] not in ('queued', 'running'):
                return job
            jobs.perform(p, job['id'])
        self.fail('translation did not stop')

    def test_glossary_hit_avoids_api_but_manual_translation_still_calls_it(self):
        p = self.make('바닷가')
        p.save_term({'source': '바닷가', 'target': '海边'})
        with patch.object(ai, 'translate_text') as call:
            run = self.run_job(p)
            call.assert_not_called()
            self.assertEqual(run['usage']['cached'], 1)
            row = p.page({})['rows'][0]
            self.assertEqual(row['target'], '海边')
            call.return_value = {str(row['id']): '海滨'}
            self.run_job(p, [row['id']])
            call.assert_called_once()
            self.assertEqual(p.page({})['rows'][0]['target'], '海滨')

    def test_minecraft_groups_names_but_not_different_types_or_descriptions(self):
        path = self.game / 'assets/example/lang'
        path.mkdir(parents=True)
        keys = ['item.test.one', 'item.test.two', 'block.test.one', 'item.test.one.desc']
        (path / 'en_us.json').write_text(json.dumps(dict.fromkeys(keys, 'Berry')), encoding='utf-8')
        p = self.make()

        def model(settings, key, body):
            return {row['id']: '译文' + row['id'] for row in body['entries']}

        with patch.object(ai, 'translate_text', side_effect=model) as call:
            run = self.run_job(p)
            self.assertEqual(run['state'], 'done', run)
            self.assertEqual(len(call.call_args.args[2]['entries']), 3)
            result = {r['slot']: r['target'] for r in p.page({})['rows']}
            self.assertEqual(result[keys[0]], result[keys[1]])
            self.assertEqual(len(set(result.values())), 3)

    def test_repair_deduplicates_repeated_omissions(self):
        p = self.make('바닷가', '달빛길', '커다란 숲', '달빛길', '고요한 밤', '바닷가')
        calls = []

        def model(settings, key, body):
            rows = body['entries']
            calls.append([row['source'] for row in rows])
            return {r['id']: '译文' for r in (rows[2:] if len(calls) == 1 else rows)}

        with patch.object(ai, 'translate_text', side_effect=model):
            result = self.run_job(p)
        self.assertEqual(result['counts']['done'], 6)
        self.assertEqual(result['usage']['cached'], 2)
        self.assertEqual([len(c) for c in calls], [4, 2])
        self.assertEqual(calls[1], calls[0][:2])

    def test_repair_groups_only_omissions_and_switches_to_legacy(self):
        p = self.make('봄볕', '겨울', '여름', '가을')
        calls = []

        def model(settings, key, body):
            ids = [r['id'] for r in body['entries']]
            calls.append((body['compact'], ids))
            return dict.fromkeys(ids[:2], '季节')

        with patch.object(ai, 'translate_text', side_effect=model):
            self.assertEqual(self.run_job(p)['state'], 'done')
        self.assertEqual([v for v, _ in calls], [True, False])
        self.assertEqual(len(calls[0][1]), 4)
        self.assertEqual(calls[0][1][2:], calls[1][1])

    def test_stop_empty_batches_keep_glossary_and_resume_only_unfinished(self):
        p = self.make('해바라기', '물방울', '분홍색', '푸른빛', '별나라', '시장', '눈사람')
        p.save_term({'source': '해바라기', 'target': '向日葵'})
        with patch.object(ai, 'translate_text', side_effect=ai.BatchFormatError('invalid')) as request:
            result = self.run_job(p)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(result['state'], 'partial')
            self.assertIn('连续两批', result['error'])
            self.assertEqual(result['counts']['done'], 1)
        jobs.control(p, result['id'], 'retry')

        def model(settings, key, body):
            self.assertNotIn('해바라기', [r['source'] for r in body['entries']])
            return {r['id']: '译文' for r in body['entries']}

        with patch.object(ai, 'translate_text', side_effect=model) as retry:
            self.assertEqual(self.finish(p)['counts']['done'], 7)
            retry.assert_called_once()

    def test_oversize_split_keeps_first_half_if_second_fails(self):
        body = {'batchId': 'a', 'entries': [{'id': str(i)} for i in range(8)]}
        seen = []

        def model(settings, key, data):
            seen.append(data['batchId'])
            if len(seen) == 1:
                raise ai.RequestTooLarge('413')
            if len(seen) == 3:
                raise ValueError('offline')
            return {r['id']: '译文' for r in data['entries']}

        with patch.object(ai, 'translate_text', side_effect=model):
            values, errors = model_center.split_translate({}, '', body, 1)
        self.assertEqual(set(values), set('0123'))
        self.assertEqual(set(errors), set('4567'))
        self.assertEqual(len(set(seen)), 3)

    def test_compact_wire_and_response_guard(self):
        data = {
            'batchId': 'id',
            'style': '奇幻风格',
            'glossary': [],
            'referenceOnly': [],
            'entries': [
                {
                    'id': str(i),
                    'context': 'assets/farmersdelight/lang/en_us.json · item.farm.test' + str(i),
                    'source': 'Apple',
                    'protected': [],
                }
                for i in range(24)
            ],
        }
        data['entries'][0].update(source='Apple %s', protected=['%s'])
        response = '{"batchId":"id","translations":{"0":"苹果 %s"}}'
        with patch.object(
            ai, 'request', return_value={'choices': [{'message': {'content': '译文\\n' + response}}]}
        ) as post:
            for compact in (False, True):
                self.assertEqual(
                    ai.translate_text(
                        {'model': 'x', 'address': 'http://localhost'}, '', dict(data, compact=compact)
                    ),
                    {'0': '苹果 %s'},
                )
            full, short = [c.args[1]['messages'][1]['content'] for c in post.call_args_list]
        self.assertLess(len(short), len(full) * 0.75)
        self.assertNotIn('奇幻风格', short)
        self.assertEqual(json.loads(short)['entries'][0]['protected'], ['%s'])
        for bad in (
            response.replace('"id"', '"wrong"'),
            response + response,
            '{"batchId":"id","translations":{"0":"a","0":"b"}}',
        ):
            with self.assertRaises(ai.BatchFormatError):
                ai.parse_translations(bad, data)

    def test_index_preserves_order_boundaries_and_unicode(self):
        items = [
            {'source': s, 'target': '译'}
            for s in ('apple', 'App', '水', '달', '달빛', 'A', '봄', '草莓', '草莓酱')
        ]
        corpus = 'APPLE green apples A 달빛 봄날 水 草莓酱'
        self.assertEqual(TermIndex(items).match(corpus), auto_translate.glossary_for(items, corpus))
