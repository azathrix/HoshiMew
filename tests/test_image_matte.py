import unittest
from io import BytesIO
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from universal_translator import image_matte
from universal_translator import project_ai as ai


def png(image):
    out = BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def buttons(width=192):
    source = Image.new('RGBA', (width, 96))
    d = ImageDraw.Draw(source)
    d.rounded_rectangle((12, 16, 79, 55), 8, fill=(110, 120, 130, 105))
    d.rectangle((28, 24, 37, 41), fill=(245, 245, 245, 255))
    target = source.copy()
    d = ImageDraw.Draw(target)
    d.rectangle((28, 24, 37, 41), fill=(110, 120, 130, 105))
    d.rectangle((39, 24, 48, 41), fill=(245, 245, 245, 255))
    return source, target


class TransparentAtlas(unittest.TestCase):
    def test_only_image_terms_grounded_in_resource_name_reach_the_prompt(self):
        source, target = buttons()
        raw = png(image_matte.reference(target, image_matte.key_colour(source)))
        terms = [{'source': '코인', 'target': '彩虹币'}, {'source': '스킵', 'target': '跳过'}]
        with patch.object(ai, 'generate_image', return_value=raw) as generate:
            ai.translate_image(
                {}, '', png(source), 'UI/BTN_스킵.PNG', terms, '', lambda _: None, lambda: False
            )
        prompt = generate.call_args.args[3]
        self.assertIn('跳过', prompt)
        self.assertNotIn('彩虹币', prompt)

    def test_fully_transparent_source_needs_no_model_call(self):
        raw = png(Image.new('RGBA', (40, 20)))
        with patch.object(ai, 'request') as network:
            self.assertEqual(ai.translate_image({}, '', raw, '', [], '', lambda _: None, lambda: False), raw)
        network.assert_not_called()

    def test_detached_letters_are_replaced_instead_of_cut_to_old_strokes(self):
        src = Image.new('RGBA', (128, 60))
        d = ImageDraw.Draw(src)
        d.rectangle((5, 5, 28, 34), fill='blue')
        d.rectangle((48, 14, 58, 30), fill='white')
        target = src.copy()
        d = ImageDraw.Draw(target)
        d.rectangle((48, 14, 58, 30), fill=(0, 0, 0, 0))
        d.rectangle((64, 15, 68, 30), fill='white')
        key = image_matte.key_colour(src)
        output = image_matte.restore(src, image_matte.reference(target, key), key)
        np.testing.assert_array_equal(np.asarray(output)[:, :, 3], np.asarray(target)[:, :, 3])

    def test_edits_across_tile_boundary_match_single_tile(self):
        source, target = buttons()
        src_wide = Image.new('RGBA', (920, 96))
        dst_wide = src_wide.copy()
        src_wide.paste(source, (729, 0))
        dst_wide.paste(target, (729, 0))
        key = image_matte.key_colour(source)
        small = image_matte.restore(source, image_matte.reference(target, key), key)
        wide = image_matte.restore(src_wide, image_matte.reference(dst_wide, key), key)
        np.testing.assert_array_equal(np.asarray(wide)[:, 729:920], np.asarray(small)[:, :191])

    def test_reconstructs_translucent_button_and_new_strokes_preserving_outer_pixels(self):
        source, translated = buttons()
        key = image_matte.key_colour(source)
        plate = image_matte.reference(translated, key)
        output = np.array(image_matte.restore(source, plate, key))
        np.testing.assert_array_equal(output[:, 82:], np.asarray(source)[:, 82:])
        np.testing.assert_array_equal(output[18:22], np.asarray(source)[18:22])
        self.assertAlmostEqual(int(output[32, 33, 3]), 105, delta=8)
        self.assertGreater(output[32, 45, 3], 245)
        self.assertLess(np.ptp(output[32, 45, :3]), 10)

    def test_rejects_checkerboard_and_one_shifted_label_in_large_empty_canvas(self):
        source, translated = buttons(1024)
        key = image_matte.key_colour(source)
        plate = image_matte.reference(translated, key)
        dirty = plate.copy()
        ImageDraw.Draw(dirty).rectangle((850, 40, 861, 52), fill='white')
        with self.assertRaisesRegex(image_matte.ImageQualityError, '移出'):
            image_matte.restore(source, dirty, key)
        with self.assertRaises(image_matte.ImageQualityError):
            image_matte.restore(source, Image.new('RGB', source.size, 'gray'), key)

    def test_legacy_flattened_result_uses_one_keyed_submission_and_resumes_by_saved_id(self):
        source, translated = buttons()
        key = image_matte.key_colour(source)
        raw = png(image_matte.reference(translated, key))
        checkpoints, calls = [], []

        def generate(settings, token, img, prompt, remote, save, stop, progress, colour):
            calls.append((remote, colour))
            if remote == 'legacy':
                return png(Image.new('RGB', source.size, 'gray'))
            if not remote:
                save('replacement')
            return raw

        args = {}, '', png(source), '按钮', []
        with patch.object(ai, 'generate_image', side_effect=generate):
            first = ai.translate_image(*args, 'legacy', checkpoints.append, lambda: False)
            self.assertEqual(checkpoints[-1], 'matte:replacement')
            resumed = ai.translate_image(*args, checkpoints[-1], checkpoints.append, lambda: False)
        self.assertEqual(first, resumed)
        self.assertEqual(calls, [('legacy', None), ('', key), ('replacement', key)])

    def test_transient_read_retries_only_the_read_and_honours_pause(self):
        stages = []
        with (
            patch.object(ai.time, 'sleep'),
            patch.object(
                ai,
                'request',
                side_effect=[
                    ai.TemporaryModelError('timeout'),
                    b'ok',
                ],
            ) as read,
        ):
            self.assertEqual(ai.read_remote(read, lambda: False, stages.append), b'ok')
            self.assertEqual(read.call_count, 2)
        with (
            patch.object(ai.time, 'sleep'),
            patch.object(ai, 'request', side_effect=ai.TemporaryModelError('timeout')) as read,
        ):
            with self.assertRaises(InterruptedError):
                ai.read_remote(read, lambda: bool(read.call_count), stages.append)
            self.assertEqual(read.call_count, 1)
