import hashlib
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from universal_translator import atlas_labels as atlas
from universal_translator import project_ai as ai
from universal_translator import project_jobs as jobs
from universal_translator.picture_regions import encode
from universal_translator.project import Project
from universal_translator.workspace import Workspace


def buttons():
    image = Image.new('RGBA', (80, 96))
    pen = ImageDraw.Draw(image)
    for i in range(4):
        y = i * 24
        pen.rectangle((4, y + 2, 75, y + 21), fill=(20, 88, 120, 255))
        colour = 'white' if i < 3 else 'gray'
        # One pressed state is offset by a pixel.
        for x in range(27, 53, 5):
            left = x + (i == 2)
            pen.rectangle((left, y + 6, left + 1, y + 15), fill=colour)
    return image


def plate():
    image = Image.new('RGB', (1024, 1024), 'black')
    pen = ImageDraw.Draw(image)
    pen.rectangle((430, 444, 590, 544), outline='white', width=18)
    return encode(image)


class AtlasTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        game = self.root / 'game'
        path = game / 'DATA/INTERFACE/UI_BUTTON.PNG'
        path.parent.mkdir(parents=True)
        self.source = encode(buttons())
        path.write_bytes(self.source)
        self.p = Project.create(
            self.root / 'project',
            '按钮图集',
            game,
            'latale',
            Workspace(self.root / 'workspace.db'),
            ai.Credentials(self.root / 'keys'),
        )
        self.p.configure(
            {
                'text': {'address': 'http://localhost/v1', 'model': 'text'},
                'image': {
                    'address': 'http://localhost/v1',
                    'model': 'pic',
                    'protocol': 'grsai',
                    'atlas': True,
                    'visionModel': 'vision',
                },
            }
        )
        self.p.scan()

    def test_shared_glyphs_keep_state_offsets_colours_and_gaps(self):
        source = buttons()
        groups = atlas.detect(source)
        self.assertEqual([len(g) for g in groups], [4])
        self.assertEqual([item.box[0] for item in groups[0]], [27, 27, 28, 27])
        masks = atlas.extract_masks(plate(), 1)
        result = np.array(Image.open(BytesIO(atlas.compose(source, groups, masks))))
        before = np.array(source)
        np.testing.assert_array_equal(before[:, :, 3], result[:, :, 3])
        np.testing.assert_array_equal(before[:, :20], result[:, :20])
        pixels = [result[y : y + 10, x : x + 27, 0] for x, y in [item.box[:2] for item in groups[0]]]
        for other in pixels[1:]:
            np.testing.assert_array_equal(pixels[0] > 20, other > 20)
        self.assertGreater(pixels[0].max(), pixels[-1].max())
        self.assertFalse(np.array_equal(before, result))

    def test_legacy_corrections_require_identical_bytes_and_all_state_boxes(self):
        groups = atlas.detect(buttons())
        labels = [{'ko': '공유', 'box': list(label.box)} for label in groups[0]]
        record = {'sourceSha256': hashlib.sha256(self.source).hexdigest(), 'labels': labels}
        manifest = self.root / 'image-patch-plan.json'
        manifest.write_text(json.dumps({'assets': [record]}), 'utf8')
        self.assertEqual(atlas.reconcile(groups, ['wrong'], self.source, self.root), ['공유'])
        self.assertEqual(atlas.reconcile(groups, ['wrong'], b'changed', self.root), ['wrong'])
        labels[-1]['ko'] = 'other'
        manifest.write_text(json.dumps({'assets': [record]}), 'utf8')
        self.assertEqual(atlas.reconcile(groups, ['wrong'], self.source, self.root), ['wrong'])

    def test_job_resumes_at_verification_and_keeps_glossary_translation(self):
        with self.p.db() as db:
            db.executemany('INSERT INTO terms VALUES (?,?)', [('공유', '分享'), ('기타', '其他')])
        self.assertEqual(jobs.enqueue(self.p, {}), 1)
        jid = jobs.jobs(self.p)[0]['id']
        with (
            patch.object(
                atlas, 'recognize', side_effect=[['공유'], ai.TemporaryModelError('长时间限流', 60), ['分享']]
            ) as ocr,
            patch.object(ai, 'translate_text', return_value={'1': '共享'}) as translate,
            patch.object(ai, 'generate_image', return_value=plate()) as generate,
        ):
            jobs.perform(self.p, jid)
            self.assertEqual(jobs.jobs(self.p)[0]['state'], 'failed')
            with self.p.db() as db:
                self.assertFalse(db.execute('SELECT target FROM entries').fetchone()[0])
            jobs.control(self.p, jid, 'retry')
            jobs.perform(self.p, jid)
            jobs.perform(self.p, jid)
            self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')
            self.assertEqual(ocr.call_count, 3)
            self.assertEqual(ocr.call_args.args[0]['model'], 'vision')
            translate.assert_called_once()
            batch = translate.call_args.args[2]
            self.assertEqual(len(batch['entries']), 1)
            self.assertEqual(batch['glossary'], [{'source': '공유', 'translation': '分享'}])
            generate.assert_called_once()
            self.assertIn('分享', generate.call_args.args[3])
            self.assertNotIn('共享', generate.call_args.args[3])
        with self.p.db() as db:
            data = json.loads(db.execute('SELECT data FROM atlas_work').fetchone()[0])
            self.assertEqual(data['targets'], ['分享'])
            self.assertEqual(len(data['boxes'][0]), 4)
            self.assertEqual(data['fixed'], [])

    def test_missing_label_can_be_retried_without_drawing_a_blank_result(self):
        jobs.enqueue(self.p, {})
        jid = jobs.jobs(self.p)[0]['id']
        with (
            patch.object(atlas, 'recognize', side_effect=[[''], ['공유'], ['错误']]),
            patch.object(ai, 'translate_text', return_value={'1': '分享'}),
            patch.object(ai, 'generate_image', return_value=plate()) as generate,
            patch.object(atlas, 'local_mask', return_value=Image.new('L', (20, 12), 255)) as repair,
        ):
            jobs.perform(self.p, jid)
            generate.assert_not_called()
            jobs.control(self.p, jid, 'retry')
            jobs.perform(self.p, jid)
            generate.assert_called_once()
            repair.assert_called_once_with('分享')
            with self.p.db() as db:
                self.assertEqual(
                    json.loads(db.execute('SELECT data FROM atlas_work').fetchone()[0])['fixed'], [0]
                )
                self.assertEqual(db.execute('SELECT status FROM entries').fetchone()[0], 'draft')

    def test_interrupted_readback_auto_retries_only_this_group(self):
        samples = [Image.new('L', (20, 12), 255)]
        messages = []
        cache = {}
        with (
            patch.object(atlas, 'recognize', side_effect=[ai.TemporaryModelError('断线'), ['分享']]) as read,
            patch.object(ai.time, 'sleep'),
        ):
            self.assertEqual(
                atlas.verify({}, '', samples, ['分享'], lambda: False, messages.append, cache, lambda: None),
                [],
            )
            self.assertEqual(cache, {'0': '分享'})
            self.assertIn('自动重连', messages[-1])
            atlas.verify({}, '', samples, ['分享'], lambda: False, messages.append, cache, lambda: None)
            self.assertEqual(read.call_count, 2)

    def test_rejects_missing_or_invalid_ocr_identifiers(self):
        sample = Image.new('L', (30, 12), 255)
        info = {'address': 'http://localhost/v1', 'model': 'vision'}
        for payload in ['{"2":"공유"}', '["공유"]', '{"1":42}']:
            reply = {'choices': [{'message': {'content': payload}}]}
            with patch.object(ai, 'request', return_value=reply), self.assertRaises(atlas.ImageQualityError):
                atlas.recognize(info, '', [sample], 'ko')

    def test_unmatched_images_use_standard_path_without_text_model(self):
        image = encode(Image.new('RGBA', (40, 20), 'orange'))
        with patch.object(ai, 'request') as network:
            result = atlas.run(self.p, {}, {}, '', image, '', [], '', None, lambda: False, None, {}, None)
        self.assertIsNone(result)
        network.assert_not_called()
