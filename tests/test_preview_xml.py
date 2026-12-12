import codecs
import unittest

from game_plugins.latale.preview_xml import FIELD, patch_ui_xml


def ui_document(attribute):
    return codecs.BOM_UTF16_LE + (
        '<?xml version="1.0" encoding="utf-16"?>\r\n'
        '<UI>\r\n<!-- note -->\r\n<WINDOW InstanceID="fixture">'
        f'<SUB_ATTR ATTR_BASE_COMMENT="확인" {FIELD}="{attribute}"/>'
        '</WINDOW>\r\n</UI>\r\n'
    ).encode('utf-16-le')


class PreviewXmlTests(unittest.TestCase):
    def test_preserves_surrounding_bytes_and_escapes_translation(self):
        output, cells = patch_ui_xml(ui_document(r'확인 &amp; 20%\n'), {
            r'확인 & 20%\n': r'确认 & " 20%\n',
        })
        self.assertEqual(output, ui_document(r'确认 &amp; &quot; 20%\n'))
        self.assertEqual(cells, {r'확인 & 20%\n': 1})

    def test_rejects_incomplete_or_invalid_translation(self):
        source = ui_document(r'확인 20%\n')
        with self.assertRaisesRegex(ValueError, '缺少译文'):
            patch_ui_xml(source, {})
        with self.assertRaisesRegex(ValueError, '占位符'):
            patch_ui_xml(source, {r'확인 20%\n': '确认 20%'})

    def test_preserves_uppercase_breaks(self):
        source = ui_document(r'확인\N다음')
        with self.assertRaisesRegex(ValueError, '占位符'):
            patch_ui_xml(source, {r'확인\N다음': r'确认\n下一项'})
        output, _ = patch_ui_xml(source, {r'확인\N다음': r'确认\N下一项'})
        self.assertEqual(output, ui_document(r'确认\N下一项'))

    def test_reviewed_subset_preserves_all_other_attributes(self):
        source = ui_document('확인').replace(
            '</WINDOW>'.encode('utf-16-le'),
            f'<SUB_ATTR {FIELD}="다음"/></WINDOW>'.encode('utf-16-le'),
        )
        with self.assertRaisesRegex(ValueError, '缺少译文'):
            patch_ui_xml(source, {'확인': '确认'})
        output, changes = patch_ui_xml(source, {'확인': '确认'}, complete=False)
        self.assertEqual(output, source.replace(f'{FIELD}="확인"'.encode('utf-16-le'),
                                                f'{FIELD}="确认"'.encode('utf-16-le')))
        self.assertEqual(changes, {'확인': 1})
