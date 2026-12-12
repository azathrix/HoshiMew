import json
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from universal_translator.plugins import Entry, Scan


LANG_PATH = re.compile(r'assets/([a-z0-9_.-]+)/lang/en_us\.json')
MC_TOKENS = re.compile(r'%(?:\d+\$)?s|%%|§[0-9a-fk-or]|[\r\n]', re.IGNORECASE)


def minecraft_languages(source):
    with ZipFile(BytesIO(source)) as archive:
        names = set(archive.namelist())
        for path in sorted(names):
            match = LANG_PATH.fullmatch(path)
            if match is None:
                continue

            def read(member):
                if member not in names:
                    return {}
                if archive.getinfo(member).file_size > 4_000_000:
                    raise ValueError('模组的语言文件超过 4 MB')
                data = json.loads(archive.read(member).decode('utf-8-sig'))
                if not isinstance(data, dict) or any(not isinstance(v, str) for v in data.values()):
                    raise ValueError(f'无效的语言文件 {member}')
                return data

            yield match[1], read(path), read(path.removesuffix('en_us.json') + 'zh_cn.json')


class Minecraft:
    name = 'Minecraft 模组语言文件'
    game = 'minecraft'
    language = 'en'
    extensions = ('.jar', '.zip')
    help = '上传 Minecraft Java 1.20.1 模组 JAR。首版处理物品名和方块名。'
    reuse_source = False

    def scan(self, name, source):
        entries = []
        terms = {}
        for namespace, english, chinese in minecraft_languages(source):
            for key, value in english.items():
                if not key.startswith(('item.', 'block.')) or not value.strip():
                    continue
                existing = chinese.get(key, '')
                if existing.strip() and existing != value:
                    terms.setdefault(value, set()).add(existing)
                entries.append(
                    Entry(
                        f'{namespace}/{key}',
                        value,
                        key,
                        tuple(MC_TOKENS.findall(value)),
                        existing if existing.strip() else '',
                    )
                )
        return Scan(
            entries, [(word, next(iter(values))) for word, values in terms.items() if len(values) == 1]
        )

    def validate(self, entry, translation):
        if tuple(MC_TOKENS.findall(translation)) != entry.tokens:
            raise ValueError('译文改动了 Minecraft 占位符、颜色标记或换行')

    def write(self, name, source, translations):
        entries = self.scan(name, source).entries
        languages = {}
        for entry in entries:
            if entry.key in translations:
                namespace, key = entry.key.split('/', 1)
                languages.setdefault(namespace, {})[key] = translations[entry.key]
        if sum(map(len, languages.values())) != len(translations):
            raise ValueError('有译文无法定位到 Minecraft 语言键，请重新导入原件')
        output = BytesIO()
        with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
            archive.writestr(
                'pack.mcmeta',
                json.dumps(
                    {'pack': {'pack_format': 15, 'description': '本地翻译工作台'}}, ensure_ascii=False
                ),
            )
            for namespace, values in languages.items():
                archive.writestr(
                    f'assets/{namespace}/lang/zh_cn.json',
                    json.dumps(values, ensure_ascii=False, indent=2) + '\n',
                )
        return f'{Path(name).stem}-zh_cn.zip', output.getvalue()


READERS = {'minecraft-lang': Minecraft()}
