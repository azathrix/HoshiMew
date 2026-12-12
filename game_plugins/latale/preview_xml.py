import codecs
import hashlib
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from .formats import HANGUL, NUMBERS, TOKENS, file_digest


XML_MANIFEST = 'ui-xml-preview.json'
REVIEWED_XML_MANIFEST = 'ui-xml-reviewed.json'
XML_PREFIX = 'DATA/INTERFACE/UI/'
XML_GLOB = XML_PREFIX + '*.XML'
BARY = 'BARY.SPF'
FIELD = 'ATTR_STATIC_DEFAULT_TEXT'
VALUE = re.compile(rf'(?<![\w:.\-]){FIELD}\s*=\s*(["\'])(.*?)\1', re.DOTALL)
HAN = re.compile(r'[\u3400-\u9fff]')
XML_TOKENS = re.compile(r'\\+[NRT]|' + TOKENS.pattern)


def xml_resource_path(path: str) -> Path:
    if not path.startswith(XML_PREFIX) or not re.fullmatch(r'[A-Z0-9_.-]+\.XML', path[len(XML_PREFIX):]):
        raise ValueError(f'无效的 BARY UI XML 路径（{path}）')
    name = path[len(XML_PREFIX):].split('.')[0]
    if re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]', name):
        raise ValueError(f'无效的 BARY UI XML 路径（{path}）')
    return Path(path)


def ui_xml_locations(data: bytes) -> list[tuple[str, str]]:
    if not data.startswith(codecs.BOM_UTF16_LE):
        raise ValueError('UI XML 缺少 UTF-16 LE BOM')
    try:
        tree = ElementTree.fromstring(data)
    except ElementTree.ParseError as error:
        raise ValueError('UI XML 解析失败') from error
    locations = []
    windows = set()
    for window in tree.iter('WINDOW'):
        if window.get('ClassID') != 'WNDID_CTRL_STATIC':
            continue
        for attributes in window.findall('SUB_ATTR'):
            source = attributes.get(FIELD, '')
            if not HANGUL.search(source):
                continue
            window_id = window.get('InstanceID')
            if not window_id or window_id in windows:
                raise ValueError(f'UI XML 控件 ID 缺失或重复（{window_id}）')
            windows.add(window_id)
            locations.append((window_id, source))
    return locations


def validate_xml_translation(source: str, translation: str) -> None:
    if not isinstance(translation, str) or not HAN.search(translation) or HANGUL.search(translation):
        raise ValueError(f'UI XML 的译文须包含中文且无残留韩文（{source!r}）')
    if (XML_TOKENS.findall(source) != XML_TOKENS.findall(translation)
            or NUMBERS.findall(source) != NUMBERS.findall(translation)):
        raise ValueError(f'UI XML 译文改动了占位符、换行标记或数字（{source!r}）')


def patch_ui_xml(data: bytes, translations: dict[str, str], *,
                 complete: bool = True) -> tuple[bytes, Counter[str]]:
    if not data.startswith(codecs.BOM_UTF16_LE):
        raise ValueError('UI XML 缺少 UTF-16 LE BOM')
    text = data[len(codecs.BOM_UTF16_LE):].decode('utf-16-le')
    tree = ElementTree.fromstring(data)
    attributes = [node.attrib[FIELD] for node in tree.iter() if FIELD in node.attrib]
    changes = Counter()
    expected = []
    chunks = []
    offset = 0
    for source, match in zip(attributes, VALUE.finditer(text), strict=True):
        quote, raw = match.groups()
        decoded = (ElementTree.fromstring(f'<a v={quote}{raw}{quote}/>').get('v')
                   if re.search(r'[&\t\r\n]', raw) else raw)
        if source != decoded:
            raise ValueError('UI XML 属性位置校验失败')
        if not HANGUL.search(source):
            expected.append(source)
            continue
        if source not in translations:
            if complete:
                raise ValueError(f'UI XML 缺少译文（{source!r}）')
            expected.append(source)
            continue
        translation = translations[source]
        validate_xml_translation(source, translation)
        escaped = escape(translation, {'"': '&quot;', "'": '&apos;', '\t': '&#9;', '\n': '&#10;', '\r': '&#13;'})
        chunks.extend((text[offset:match.start(2)], escaped))
        offset = match.end(2)
        expected.append(translation)
        changes[source] += 1
    if not changes:
        return data, changes
    chunks.append(text[offset:])
    output = codecs.BOM_UTF16_LE + ''.join(chunks).encode('utf-16-le')
    nodes = ElementTree.fromstring(output).iter()
    if [node.attrib[FIELD] for node in nodes if FIELD in node.attrib] != expected:
        raise ValueError('UI XML 译文回读校验失败')
    return output, changes


def build_ui_xml_manifest(release: Path, translations: dict[str, str], bary_sha256: str) -> dict:
    images = release / 'images'
    if file_digest(images / 'archives' / BARY) != bary_sha256:
        raise ValueError('原版 BARY.SPF 的指纹校验失败')
    source = images / 'originals' / 'BARY'
    files = {}
    used = Counter()
    for path in sorted((source / XML_PREFIX).glob('*.XML')):
        data = path.read_bytes()
        try:
            output, changes = patch_ui_xml(data, translations)
        except ValueError as error:
            raise ValueError(f'{path.name}：{error}') from error
        if not changes:
            continue
        files[path.relative_to(source).as_posix()] = {
            'sourceSha256': hashlib.sha256(data).hexdigest(),
            'outputSha256': hashlib.sha256(output).hexdigest(),
            'cells': sum(changes.values()),
        }
        used.update(changes)
    if not files or used.keys() != translations.keys():
        raise ValueError('UI XML 译文与 BARY 里的原文范围不一致')
    return {'barySha256': bary_sha256, 'files': files, 'translations': translations}
