import json
import struct
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from game_plugins.latale.formats import SPF_ENTRY, file_digest
from test_workspace import ldt
from universal_translator import picture_regions, project_jobs as jobs
from universal_translator.project import Project
from universal_translator.project_ai import Credentials, png_bytes
from universal_translator.project_build import build
from universal_translator.project_formats import quest_language
from universal_translator.project_import import import_workspace
from universal_translator.workspace import Workspace


def png(color, size=(16, 16)):
    buf = BytesIO()
    Image.new('RGBA', size, color).save(buf, 'PNG')
    return buf.getvalue()


def mock_text(info, key, batch):
    return {e['id']: '中文' + ''.join(e['protected']) for e in batch['entries']}


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / 'game'
        self.src.mkdir()
        self.shared = Workspace(self.base / 'app.sqlite3')
        self.credentials = Credentials(self.base / 'keys')

    def create(self, game):
        p = Project.create(self.base / 'project', '测试', self.src, game, self.shared, self.credentials)
        p.configure(
            {
                'text': {'address': 'http://localhost/v1', 'model': 'fixture'},
                'image': {'address': 'http://localhost/v1', 'model': 'pic', 'protocol': 'openai'},
            }
        )
        return p

    def test_applied_cvoice_uses_verified_original_under_its_logical_name(self):
        installed = self.src / 'CVOICE.SPF'
        folder = self.src / '.latale-workbench-cvoice'
        folder.mkdir()
        backup = folder / 'original.spf'
        table = ldt('지도')
        member = SPF_ENTRY.pack(b'DATA/LDT/MAP_INFO.LDT', 0, len(table), 1)
        footer = struct.pack('<II128xI', len(member), 13, 123)
        backup.write_bytes(table + member + footer)
        installed.write_bytes(b'localized CVOICE overlay')
        state = {'originalSha256': file_digest(backup), 'previewSha256': file_digest(installed)}
        (folder / 'transaction.json').write_text(json.dumps(state), encoding='utf8')
        p = self.create('latale')
        p.scan()
        row = p.page({})['rows'][0]
        self.assertEqual((row['grp'], row['source']), ('CVOICE.SPF', '지도'))
        self.assertIn('1 个沿用缓存', p.scan())
        with p.db() as db:
            self.assertEqual(db.execute('SELECT path,hash FROM containers').fetchone()[:],
                             ('CVOICE.SPF', state['originalSha256']))
        backup.write_bytes(b'wrong version')
        with self.assertRaisesRegex(ValueError, '原版备份'):
            p.scan()
        self.assertEqual(p.page({})['rows'][0]['id'], row['id'])
        self.assertEqual(file_digest(installed), state['previewSha256'])
        installed.write_bytes(b'unrecognized update')
        with self.assertRaisesRegex(ValueError, '应用记录不一致'):
            p.scan()

    def mod(self, name, en, zh=None):
        file = self.src / 'mods' / name
        file.parent.mkdir(exist_ok=True)
        with ZipFile(file, 'w') as z:
            z.writestr('assets/farm/lang/en_us.json', json.dumps(en))
            z.writestr('assets/farm/lang/zh_cn.json', json.dumps(zh or {}))
            z.writestr('assets/farm/textures/gui/help.png', png('white'))
        return file

    def test_batch_preview_matches_submit_and_rejects_changed_counts(self):
        self.mod('farm.jar', {'item.seed': 'Seed', 'item.soil': 'Soil'}, {'item.soil': '土'})
        p = self.create('minecraft')
        p.scan()
        original = jobs.preview(p, {})
        self.assertEqual(original, {'text': 1, 'image': 1})
        self.assertEqual(jobs.preview(p, {'query': 'Soil'}), {'text': 0, 'image': 0})
        row = p.page({'query': 'Soil'})['rows'][0]
        self.assertEqual(jobs.preview(p, {'ids': [row['id']]}), {'text': 1, 'image': 0})
        self.assertEqual(jobs.enqueue(p, {'reader': 'png', 'expected': {'text': 0, 'image': 1}}), 1)
        with self.assertRaisesRegex(ValueError, '数量已变化'):
            jobs.enqueue(p, {'expected': original})
        self.assertEqual(len(jobs.jobs(p)), 1)
        self.assertEqual(jobs.preview(p, {}), {'text': 1, 'image': 0})
        self.assertEqual(jobs.enqueue(p, {'expected': {'text': 1, 'image': 0}}), 1)

    def test_image_sequence_keeps_order_and_pages_read_live_revisions(self):
        self.mod('farm.jar', {'item.seed': 'Seed'})
        p = self.create('minecraft')
        p.scan()
        row = p.page({'reader': 'png'})['rows'][0]
        picture_regions.add(p, {**row, 'rect': [0, 0, 4, 4]})
        ids = p.image_sequence({})
        self.assertEqual(len(ids), 2)
        self.assertEqual(jobs.preview(p, {'within': ids}), {'text': 0, 'image': 1})
        with p.db() as db:
            db.execute("UPDATE entries SET target=source,status='draft' WHERE id=?", (ids[1],))
        self.assertEqual(p.image_sequence({'status': 'draft', 'ids': ids}), [ids[1]])
        self.assertEqual(p.image_sequence({'reader': 'lang'}), [])
        current = p.image_page(list(reversed(ids)))
        self.assertEqual([r['id'] for r in current], list(reversed(ids)))
        p.edit(current[0], 'approve')
        self.assertEqual(p.image_page(ids)[1]['status'], 'approved')
        self.assertEqual(p.image_sequence({'status': 'draft'}), [])
        with self.assertRaisesRegex(ValueError, '条目已更新'):
            p.edit(current[0], 'approve')
        with p.db() as db:
            db.execute('UPDATE entries SET active=0 WHERE id=?', (ids[1],))
        self.assertEqual([r['id'] for r in p.image_page(ids)], ids[:1])

    def drain(self, p):
        for _ in range(50):
            pending = next((j for j in reversed(jobs.jobs(p)) if j['state'] in ('running', 'queued')), None)
            if not pending:
                return
            jobs.perform(p, pending['id'])
        self.fail('队列没有结束')

    def test_components_keep_metadata_tabs_and_spacing(self):
        from universal_translator import project_formats as fmt
        rich=[{'text':'Label: ','color':'gray'},{'index':0},' (item)']
        original=json.dumps({'x':rich,'y':'Hello'}).encode()
        leaf=fmt.Leaf('lang','test','assets/mod/lang/en_us.json',original,b'{"y":"Hi\t!"}')
        rows=list(fmt.Language().entries(leaf))
        self.assertEqual(rows[-1][-1],'Hi\t!')
        out=fmt.Language().localized(original,leaf.existing,{rows[0][0]:'名称：',rows[1][0]:'（物品）'})
        self.assertEqual(out,{'x':[{'text':'名称： ','color':'gray'},{'index':0},' （物品）']})
        source=r'&cBlood&r\n{@pagebreak}'
        self.assertEqual(fmt.protected('ftb-lang',source),['&c','&r',r'\n','{@pagebreak}'])
        with self.assertRaises(ValueError):
            fmt.validate('ftb-lang',source,r'血液&r\n{@pagebreak}')

    def test_pack_version_and_versioned_neoforge_duplicates(self):
        with ZipFile(self.src/'client.jar','w') as archive:
            archive.writestr('version.json','{"pack_version":{"resource":34}}')
        for version in ('1.9','1.11'):
            path=self.mod('farm-'+version+'.jar',{'x':version})
            with ZipFile(path,'a') as archive:
                archive.writestr('META-INF/neoforge.mods.toml',f'[[mods]]\nmodId="farm"\nversion="{version}"')
        p=self.create('minecraft')
        self.assertEqual(p.settings()['packFormat'],'34')
        self.assertIn('跳过 1',p.scan())
        self.assertEqual(p.page({'reader':'lang'})['rows'][0]['source'],'1.11')
        self.assertEqual(len(list((self.src/'mods').glob('farm*.jar'))),2)

    def test_mod_update_reuse_review_removal_conflict_and_pack(self):
        file = self.mod(
            'farm-1.jar',
            {'item.a': 'One', 'item.b': 'Two', 'block.a': 'One', 'item.official': 'Official'},
            {'item.official': '原译'},
        )
        p = self.create('minecraft')
        p.scan()
        table = p.page({'reader': 'lang'})['rows']
        unchanged, changed, removed = table[:3]
        self.assertEqual(jobs.enqueue(p, {'reader': 'lang'}), 3)
        self.assertEqual(jobs.enqueue(p, {'reader': 'lang'}), 0)
        with patch('universal_translator.project_ai.translate_text', side_effect=mock_text):
            self.drain(p)
        r = p.page({'query': 'item.a'})['rows'][0]
        p.edit(r, 'approve')
        file.unlink()
        self.mod(
            'farm-2.jar',
            {'item.a': 'One', 'item.b': 'Modified', 'item.c': 'Three', 'item.official': 'Official'},
            {'item.official': '原译'},
        )
        p.scan()
        rows = {r['slot']: r for r in p.page({'reader': 'lang'})['rows']}
        self.assertEqual(rows['item.a']['id'], unchanged['id'])
        self.assertEqual(rows['item.a']['status'], 'approved')
        self.assertEqual(rows['item.b']['previous'], '中文')
        self.assertEqual(rows['item.b']['status'], 'changed')
        self.assertNotIn(removed['slot'], rows)
        self.assertEqual(rows['item.c']['status'], 'missing')
        p.configure({'review': 'required'})
        build(p)
        with ZipFile(Path(p.last_output) / 'resourcepacks/localization-zh_cn.zip') as z:
            self.assertEqual(json.loads(z.read('assets/farm/lang/zh_cn.json')), {'item.a': '中文'})
        self.assertEqual(jobs.enqueue(p, {'reader': 'lang'}), 2)

    def test_image_region_edit_and_language_compose(self):
        self.mod('farm.jar', {})
        ftb = self.src / 'config/ftbquests/quests/lang'
        ftb.mkdir(parents=True)
        (ftb / 'en_us.snbt').write_text('{quest.title: "Title"\nquest.desc: ["Line one", "Line two"]}')
        (ftb / 'zh_cn.snbt').write_text('{"extra":"保留","quest.desc":["甲","乙"]}', encoding='utf8')
        p = self.create('minecraft')
        p.scan()
        picture = p.page({'reader': 'png'})['rows'][0]
        picture_regions.add(p, {**picture, 'rect': [1, 2, 4, 5]})
        self.assertEqual(jobs.enqueue(p, {}), 2)
        with (
            patch('universal_translator.project_ai.translate_text', side_effect=mock_text),
            patch('universal_translator.project_ai.translate_image', return_value=png('red', (4, 5))),
        ):
            self.drain(p)
        for r in p.page({'status': 'draft'})['rows']:
            p.edit(r, 'approve')
        p.configure({'review': 'required'})
        build(p)
        out = Path(p.last_output)
        with ZipFile(out / 'resourcepacks/localization-zh_cn.zip') as z:
            im = Image.open(BytesIO(z.read('assets/farm/textures/gui/help.png')))
            self.assertEqual(im.getpixel((1, 2)), (255, 0, 0, 255))
            self.assertEqual(im.getpixel((0, 0)), (255, 255, 255, 255))
        zh = quest_language((out / 'config/ftbquests/quests/lang/zh_cn.snbt').read_bytes())
        self.assertEqual(zh, {'extra': '保留', 'quest.desc': ['甲', '乙'], 'quest.title': '中文'})
        with self.assertRaisesRegex(ValueError, '比例'):
            png_bytes(png('white', (1, 2)), png('white'))

    def test_resume_partial_failure_retry_and_manual_edit_race(self):
        self.mod('many.jar', {f'item.{i}': f'Value {i}' for i in range(40)})
        p = self.create('minecraft')
        p.scan()
        jobs.enqueue(p, {'reader': 'lang'})
        jid = jobs.jobs(p)[0]['id']
        sent = []

        def provider(info, key, batch):
            sent.extend(e['id'] for e in batch['entries'])
            return mock_text(info, key, batch)

        with patch('universal_translator.project_ai.translate_text', side_effect=provider):
            jobs.perform(p, jid)
        jobs.control(p, jid, 'pause')
        recovered = Project(p.root, self.shared, self.credentials)
        self.assertEqual(jobs.jobs(recovered)[0]['counts']['done'], 16)
        jobs.control(recovered, jid, 'resume')
        with patch('universal_translator.project_ai.translate_text', side_effect=ValueError('模拟断网')):
            jobs.perform(recovered, jid)
        self.assertEqual(jobs.jobs(p)[0]['state'], 'partial')
        jobs.control(p, jid, 'retry')
        r = p.page({'status': 'missing'})['rows'][0]
        p.edit({**r, 'target': '人工编辑'}, 'edit')
        with patch('universal_translator.project_ai.translate_text', side_effect=provider):
            self.drain(p)
        self.assertEqual(len(sent), len(set(sent)))
        self.assertEqual(jobs.jobs(p)[0]['counts'], {'done': 39, 'stale': 1})
        self.assertEqual(p.page({'query': '人工编辑'})['total'], 1)

    def test_deleted_translation_discards_late_reply_and_can_be_queued_again(self):
        self.mod('farm.jar', {'item.a': 'Spring onion'})
        p = self.create('minecraft')
        p.scan()
        jobs.enqueue(p, {'reader': 'lang'})
        jid = jobs.jobs(p)[0]['id']

        def late_reply(info, key, batch):
            result = jobs.control_many(p, [jid], 'delete')
            self.assertEqual(result, {'changed': [jid], 'skipped': {}})
            return mock_text(info, key, batch)

        with patch('universal_translator.project_ai.translate_text', side_effect=late_reply):
            jobs.perform(p, jid)
        self.assertEqual(jobs.jobs(p), [])
        self.assertEqual(p.page({'reader': 'lang'})['rows'][0]['target'], '')
        self.assertEqual(jobs.enqueue(p, {'reader': 'lang'}), 1)

    def test_project_plugin_adds_game_and_folder_reader(self):
        from universal_translator import project_formats as formats
        from universal_translator.editor import Editor

        plugins = self.shared.path.parent / 'plugins'
        plugins.mkdir()
        (plugins / 'captions.py').write_text(
            """class Caption:
    kind='text'
    def entries(self,resource):
        yield 'caption',resource.data.decode(),''
    def write(self,source,translations):
        return translations['caption'].encode()

def register(api):
    api.register_game('demo','示例游戏','en')
    api.register_reader('caption',Caption(),{'demo'},lambda name:name.endswith('.caption'))
""",
            encoding='utf8',
        )
        self.addCleanup(lambda: formats.PROFILES.pop('demo', None))
        self.addCleanup(lambda: formats.READERS.pop('caption', None))
        self.addCleanup(lambda: formats.EXTENSIONS.pop('caption', None))
        editor = Editor(self.shared)
        self.assertEqual(editor.plugin_errors, [])
        (self.src / 'intro.caption').write_text('Start')
        p = self.create('demo')
        p.scan()
        row = p.page({})['rows'][0]
        p.edit({**row, 'target': '开始'}, 'edit')
        build(p)
        self.assertEqual((Path(p.last_output) / 'intro.caption').read_text('utf8'), '开始')

    def test_latale_update_preserves_review_and_retains_previous(self):
        f = self.src / 'MAP_INFO.LDT'
        f.write_bytes(ldt('감옥', '지도'))
        p = self.create('latale')
        p.scan()
        rows = p.page({})['rows']
        for row in rows:
            p.edit({**row, 'target': '人工译文'}, 'edit')
        for row in p.page({})['rows']:
            p.edit(row, 'approve')
        f.write_bytes(ldt('감옥', '새 지도', '이름'))
        p.scan()
        rows = p.page({})['rows']
        self.assertEqual([r['status'] for r in rows], ['approved', 'changed', 'missing'])
        self.assertEqual(rows[1]['previous'], '人工译文')
        self.assertEqual(jobs.enqueue(p, {}), 2)
        with patch('universal_translator.project_ai.translate_text', side_effect=mock_text):
            self.drain(p)
        self.assertEqual(jobs.enqueue(p, {}), 0)
        p.configure({'review': 'required'})
        build(p)
        self.assertNotIn('中文'.encode('gbk'), (Path(p.last_output) / 'MAP_INFO.LDT').read_bytes())

    def test_ldt_cached_and_legacy_import(self):
        (self.src / 'MAP_INFO.LDT').write_bytes(ldt(*(['감옥'] * 18 + ['지도'])))
        p = self.create('latale')
        p.scan()
        old = self.shared.add('latale-ldt', 'MAP_INFO.LDT', ldt('지도'))
        self.shared.edit(old, self.shared.entries(old)[0]['key'], '旧库地图', 0)
        self.assertIn('0 条', import_workspace(p, self.shared.path))
        jobs.enqueue(p, {})
        with patch('universal_translator.project_ai.translate_text', side_effect=mock_text) as model:
            self.drain(p)
        self.assertEqual(sum(len(call.args[-1]['entries']) for call in model.call_args_list), 2)
        p.scan()
        self.assertEqual(jobs.enqueue(p, {}), 0)
        build(p)
        self.assertIn('中文'.encode('gbk'), (Path(p.last_output) / 'MAP_INFO.LDT').read_bytes())


if __name__ == '__main__':
    unittest.main()
