import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from test_atlas_labels import buttons, plate
from universal_translator import image_entries
from universal_translator import image_pipeline as pipeline
from universal_translator import project_ai as ai
from universal_translator import project_exchange as exchange
from universal_translator import project_jobs as jobs
from universal_translator.image_recognition import remove_stroke_tails
from universal_translator.picture_regions import encode
from universal_translator.project import Project
from universal_translator.project_build import build
from universal_translator.workspace import Workspace

EMPTY = ('none', [], [])
LABELS = ('ui', ['공유'], [[[2, 3, 20, 15]]])
VALID = ('ui', ['分享'], [[[2, 3, 20, 15]]])


class ImagePipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = self.root / 'game'
        self.path = self.game / 'DATA/INTERFACE/BTN_MENU.png'
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(encode(Image.new('RGBA', (80, 48), 'blue')))
        self.out = encode(Image.new('RGBA', (80, 48), 'green'))
        self.p = Project.create(
            self.root / 'project',
            '测试',
            self.game,
            'latale',
            Workspace(self.root / 'workspace.db'),
            ai.Credentials(self.root / 'keys'),
        )
        self.p.configure(
            {
                'text': {'address': 'http://localhost/v1', 'model': 'text'},
                'image': {
                    'address': 'http://localhost/v1',
                    'protocol': 'openai',
                    'model': 'picture',
                    'smart': True,
                },
            }
        )
        self.p.save_term({'source': '공유', 'target': '分享'})
        self.p.scan()
        self.network = self.enterContext(
            patch.object(ai, 'request', side_effect=AssertionError('unexpected model request'))
        )

    def drain(self):
        for _ in range(10):
            pending = [j for j in jobs.jobs(self.p) if j['state'] in ('running', 'queued')]
            if not pending:
                return
            jobs.perform(self.p, pending[-1]['id'])
        self.fail('queue did not drain')

    def submit(self, scope=None):
        self.assertEqual(jobs.enqueue(self.p, scope or {}), 1)
        self.drain()

    def test_same_count_swapped_labels_trigger_repair(self):
        plan={'targets':['返回','开始'],'boxes':[[[10,5,30,20]],[[90,5,110,20]]]}
        self.assertEqual(pipeline.misplaced(plan,plan['targets'],plan['boxes'],(120,30)),[])
        self.assertEqual(pipeline.misplaced(plan,plan['targets'],plan['boxes'][::-1],(120,30)),plan['targets'])

    def test_icon_has_no_translation_or_build_payload_and_changed_pixels_trigger_recheck(self):
        with patch.object(pipeline, 'inspect_image', side_effect=[EMPTY, EMPTY]) as inspect:
            self.submit()
            self.assertEqual(inspect.call_count, 2)
        self.assertEqual(self.p.page({'status': 'no_text'})['total'], 1)
        self.assertEqual(jobs.enqueue(self.p, {}), 0)
        self.network.assert_not_called()
        with self.assertRaisesRegex(ValueError, '没有可打包'):
            build(self.p)
        self.path.write_bytes(self.out)
        self.p.scan()
        self.assertEqual(self.p.page({'status': 'changed'})['total'], 1)

    def test_retry_writes_one_searchable_text_and_only_raster_is_built(self):
        with (
            patch.object(pipeline, 'inspect_image', side_effect=[LABELS, LABELS, VALID]),
            patch.object(ai, 'translate_image', return_value=self.out) as draw,
        ):
            self.submit()
        self.assertEqual(draw.call_count, 2)
        self.assertEqual(draw.call_args.kwargs['assigned']['上次成图漏掉或写错的译名'], ['分享'])
        child = self.p.page({'query': '分享'})['rows'][0]
        self.assertEqual(child['kind'], 'text')
        self.assertEqual(child['positions'], LABELS[2][0])
        self.assertEqual(self.p.page({'query': '공유'})['total'], 1)
        self.assertEqual(self.p.image_sequence({}), [child['parent']])
        build(self.p)
        self.assertEqual((Path(self.p.last_output) / self.path.relative_to(self.game)).read_bytes(), self.out)
        self.p.scan()
        self.assertEqual(self.p.page({'reader': 'image-text'})['rows'][0]['id'], child['id'])
        self.path.write_bytes(self.out)
        self.p.scan()
        self.assertEqual(self.p.page({'reader': 'image-text'})['total'], 0)

    def test_mismatch_after_one_repair_never_publishes(self):
        with (
            patch.object(pipeline, 'inspect_image', return_value=LABELS),
            patch.object(ai, 'translate_image', return_value=self.out) as draw,
        ):
            self.submit()
        self.assertEqual(draw.call_count, 2)
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'failed')
        self.assertFalse(self.p.page({})['rows'][0]['target'])
        self.assertEqual(self.p.page({'reader': 'image-text'})['total'], 0)

    def test_cached_bitmap_reused_across_jobs_and_manual_change_rebuilds(self):
        with (
            patch.object(pipeline, 'inspect_image', side_effect=[LABELS, VALID]),
            patch.object(ai, 'translate_image', return_value=self.out),
        ):
            self.submit()
        (self.path.parent / 'copy.png').write_bytes(self.path.read_bytes())
        self.p.scan()
        self.submit()
        self.network.assert_not_called()
        rows = self.p.page({'reader': 'png'})['rows']
        self.assertEqual(rows[0]['target'], rows[1]['target'])
        self.assertTrue(rows[1]['analysis']['cached'])
        text = self.p.page({'reader': 'image-text'})['rows'][0]
        self.p.edit({**text, 'target': '共享'}, 'edit')
        self.assertEqual(self.p.page({'status': 'changed'})['total'], 1)
        verify = ('ui', ['共享'], VALID[2])
        with (
            patch.object(pipeline, 'inspect_image', return_value=verify),
            patch.object(ai, 'translate_image', return_value=self.out) as draw,
        ):
            self.drain()
        draw.assert_called_once()
        self.assertEqual(self.p.page({'query': '共享'})['total'], 1)
        self.assertEqual(self.p.page({'query': '分享'})['total'], 1)

    def test_mixed_button_states_keep_icon_pixels_and_edited_labels_local(self):
        # Different counts of states. The last row uses a heavier weight.
        picture = Image.new('RGBA', (190, 198))
        pen = ImageDraw.Draw(picture)
        pen.rectangle((9, 3, 42, 24), fill='navy')
        pen.line((13, 11, 35, 11), fill='white', width=3)
        for col, total in enumerate([4, 5]):
            for i in range(total):
                x, y = 2 + col * 92, 32 + 32 * i
                pen.rectangle((x, y, x + 85, y + 28), fill='navy')
                for offset in range(0, 25 + col * 5, 5):
                    pen.rectangle((x + 26 + offset, y + 9, x + 27 + offset, y + 19), fill='white')
                if i == total - 1:
                    pen.line((x + 26, y + 11, x + 29, y + 11), fill='white', width=2)
        path = self.path.with_name('UI_BUTTON_MIXED.png')
        self.path.rename(path)
        path.write_bytes(encode(picture))
        self.p.scan()
        self.p.save_term({'source': '취소', 'target': '取消'})
        with (
            patch.object(pipeline.atlas, 'recognize', side_effect=[['공유', '취소'], ['分享', '取消']]),
            patch.object(
                pipeline.atlas, 'render_pages', return_value=pipeline.atlas.extract_masks(plate(), 1) * 2
            ),
        ):
            self.submit()
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')
        entry = self.p.page({'reader': 'png'})['rows'][0]
        with Image.open(self.p.blob(entry['target'])) as result:
            self.assertEqual(result.getchannel('A').tobytes(), picture.getchannel('A').tobytes())
            self.assertEqual(result.crop((0, 0, 190, 32)).tobytes(), picture.crop((0, 0, 190, 32)).tobytes())
        rows = self.p.page({'reader': 'image-text'})['rows']
        self.assertEqual(sorted(len(r['positions']) for r in rows), [4, 5])
        self.p.edit({**rows[0], 'target': '返回'}, 'edit')
        self.drain()
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')
        self.network.assert_not_called()

    def test_bold_ink_near_sprite_margin_is_not_used_as_background(self):
        picture = Image.new('RGBA', (77, 42), 'navy')
        pen = ImageDraw.Draw(picture)
        for x in range(19, 69, 5):
            pen.rectangle((x, 15, x + 1, 25), fill='white')
        pen.line((19, 20, 68, 20), fill='white')
        labels = list(pipeline.button_states.candidates(np.asarray(picture), (0, 0, 77, 42)))
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0].box, (19, 15, 69, 26))
        pixels = np.array(picture)
        pipeline.atlas.paste_ink(pixels, labels[0], np.zeros((11, 2), dtype=np.uint8))
        self.assertFalse(pixels[:, :, 0].any())

    def test_known_original_annotation_requires_unambiguous_coverage_of_every_state(self):
        groups = pipeline.atlas.detect(buttons())
        labels = [{'ko': '공유', 'box': item.box} for item in groups[0]]

        def match(items):
            return pipeline.atlas.match_annotations(groups, ['未确认'], items)

        self.assertEqual(match(labels), ['공유'])
        self.assertEqual(match(labels[:-1]), ['未确认'])
        self.assertEqual(match(labels + [dict(labels[0], ko='다른')]), ['未确认'])

    def test_group_cache_survives_a_background_change(self):
        im = buttons()
        source = Image.new('RGBA', (170, 96))
        source.paste(im, (0, 0))
        source.paste(im, (85, 0))
        # Eight copies of the same glyph remain a single logical label.
        for y in range(4):
            source.putpixel((85 + 27 + (y == 2), y * 24 + 8), (20, 88, 120, 255))
        self.path.write_bytes(encode(source))
        self.p.scan()
        with (
            patch.object(pipeline.atlas, 'recognize', side_effect=[['공유', '공유'], ['分享', '分享']]),
            patch.object(
                pipeline.atlas, 'render_pages', return_value=pipeline.atlas.extract_masks(plate(), 1) * 2
            ) as draw,
        ):
            self.submit()
        draw.assert_called_once()
        self.assertEqual(len(self.p.page({'reader': 'image-text'})['rows'][0]['positions']), 8)
        source.putpixel((5, 4), (20, 90, 120, 255))
        self.path.write_bytes(encode(source))
        self.p.scan()
        self.submit()
        self.network.assert_not_called()
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')

    def test_edit_atlas_is_atomic_and_reuses_original_after_model_change(self):
        source = Image.new('RGBA', (170, 96))
        source.paste(buttons(), (0, 0))
        source.paste(buttons(), (85, 0))
        for y in range(4):
            source.putpixel((85 + 27 + (y == 2), y * 24 + 8), (20, 88, 120, 255))
        self.path.write_bytes(encode(source))
        self.p.save_term({'source': '취소', 'target': '取消'})
        self.p.scan()
        with (
            patch.object(pipeline.atlas, 'recognize', side_effect=[['공유', '취소'], ['分享', '取消']]),
            patch.object(
                pipeline.atlas, 'render_pages', return_value=pipeline.atlas.extract_masks(plate(), 1) * 2
            ),
        ):
            self.submit()
        pic = self.p.page({'reader': 'png'})['rows'][0]
        with self.p.db() as db:
            labels = image_entries.label_rows(db, pic['id'], pic['rev'])
        a, b = labels
        with self.assertRaisesRegex(ValueError, '已更新'):
            image_entries.save_labels(self.p, {**pic, 'changes': [{**a, 'target': '共享'}, {**b, 'rev': -1}]})
        with self.p.db() as db:
            self.assertEqual(labels, image_entries.label_rows(db, pic['id'], pic['rev']))
        self.p.configure({'text': {'address': 'https://never.invalid/v1', 'model': 'new'}})
        result = image_entries.save_labels(
            self.p, {**pic, 'changes': [{**a, 'target': '共享'}, {**b, 'target': '返回'}]}
        )
        self.assertEqual(result['count'], 2)
        self.assertEqual(len(jobs.jobs(self.p, 'queued')), 1)
        self.drain()
        self.network.assert_not_called()
        self.assertEqual(jobs.jobs(self.p)[0]['state'], 'done')
        self.assertEqual(jobs.jobs(self.p)[0]['usage']['calls'], 0)
        with self.assertRaisesRegex(ValueError, '图片已变化'):
            image_entries.save_labels(self.p, {**pic, 'changes': [a]})
        self.assertEqual(
            {r['target'] for r in self.p.page({'reader': 'image-text'})['rows']}, {'共享', '返回'}
        )

    def test_text_and_boxes_round_trip_with_picture(self):
        with (
            patch.object(pipeline, 'inspect_image', side_effect=[LABELS, VALID]),
            patch.object(ai, 'translate_image', return_value=self.out),
        ):
            self.submit()
        other = Project.create(
            self.root / 'new-project',
            '新工程',
            self.game,
            'latale',
            Workspace(self.root / 'new-workspace.db'),
            ai.Credentials(self.root / 'keys'),
        )
        other.scan()

        class Report(SimpleNamespace):
            def __call__(self, **data):
                self.progress.update(data)

            def checkpoint(self, db):
                pass

        report = Report(saved={}, progress={})
        exchange.export_results(self.p, self.root / 'exports', report)
        exchange.import_results(other, Path(report.progress['output']) / exchange.BUNDLE, None)
        self.assertEqual(other.page({'reader': 'image-text'})['rows'][0]['positions'], LABELS[2][0])
        self.assertEqual(other.page({'query': '分享'})['total'], 1)
        self.network.assert_not_called()

    def test_changing_glossary_protects_reviewed_picture(self):
        with (
            patch.object(pipeline, 'inspect_image', side_effect=[LABELS, VALID]),
            patch.object(ai, 'translate_image', return_value=self.out),
        ):
            self.submit()
        parent = self.p.page({'reader': 'png'})['rows'][0]
        self.p.edit(parent, 'approve')
        self.p.save_term({'source': '공유', 'target': '共享', 'syncImages': True})
        self.assertEqual(self.p.page({'query': '分享'})['total'], 1)
        self.assertEqual(len(jobs.jobs(self.p)), 1)

    def test_ai_repairs_untranslated_label_before_render(self):
        calls = []

        def fix(settings, key, body):
            calls.append(body['entries'])
            return {'1': '시작' if len(calls) == 1 else '开始'}

        with patch.object(ai, 'translate_text', side_effect=fix):
            targets = pipeline.atlas.translate_labels(
                {},
                '',
                ['시작'],
                [],
                'ko',
                'latale',
                'btn',
                '',
                lambda: False,
                {},
                lambda: None,
                lambda _: None,
            )
        self.assertEqual(targets, ['开始'])
        self.assertIn('repair', calls[1][0])

    def test_cleanup_only_removes_partially_erased_stem(self):
        source = Image.new('RGB', (60, 30), 'blue')
        draw = ImageDraw.Draw(source)
        for x in (8, 16):
            draw.line((x, 4, x, 14), 'white')
        revised = source.copy()
        ImageDraw.Draw(revised).line((8, 4, 8, 11), 'blue')
        clean, n = remove_stroke_tails(encode(source), encode(revised))
        self.assertEqual(n, 3)
        expected = source.convert('RGBA')
        ImageDraw.Draw(expected).line((8, 4, 8, 14), 'blue')
        self.assertEqual(clean, encode(expected))
