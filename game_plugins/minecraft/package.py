import json
from zipfile import ZIP_DEFLATED, ZipFile

from ..resources import Delivery, digest, file_digest
from .adapter import READERS


class MinecraftDelivery(Delivery):
    def __init__(self):
        super().__init__()
        self.originals = {}
        self.languages = {}

    def write_text(self, asset, reader, source, previous, values):
        if asset['reader'] == 'lang':
            self.language(asset['path'], reader.localized(source, previous, values))
        elif asset['reader'] == 'ftb-lang':
            self.add(asset, asset['path'], reader.localized(source, previous, values))
        else:
            super().write_text(asset, reader, source, previous, values)

    def language(self, path, values):
        bucket = self.languages.setdefault(path.removesuffix('en_us.json') + 'zh_cn.json', {})
        for key, value in values.items():
            if key in bucket and value != bucket[key]:
                raise ValueError(f'语言键冲突：{key}。请忽略其中一个来源或统一译名')
            bucket[key] = value

    def add(self, asset, path, data):
        if asset['reader'] == 'ftb':
            self.originals[path] = asset['hash']
        elif asset['reader'] == 'ftb-lang':
            path = path.replace('/lang/en_us', '/lang/zh_cn')
            self.originals[path] = asset['existing_hash'] if asset['existing_hash'] != digest(b'') else None
        super().add(asset, path, data)

    def publish(self, delivery, cfg, fingerprints, progress):
        for path, values in self.languages.items():
            self.collect(self.payloads, path, READERS['lang'].write(b'', values))
        pack = {p: self.payloads.pop(p) for p in list(self.payloads) if p.startswith('assets/')}
        if pack:
            folder = delivery / 'resourcepacks'
            folder.mkdir()
            pack['pack.mcmeta'] = json.dumps(
                {'pack': {'pack_format': int(cfg['packFormat']), 'description': cfg['name']}},
                ensure_ascii=False,
            ).encode()
            archive = folder / 'localization-zh_cn.zip'
            with ZipFile(archive, 'w', ZIP_DEFLATED) as z:
                for path, data in pack.items():
                    z.writestr(path, data)
            with ZipFile(archive) as z:
                if z.testzip() or any(z.read(p) != v for p, v in pack.items()):
                    raise ValueError('资源包回读失败')

        super().publish(delivery, cfg, fingerprints, progress)
        files = {
            f.relative_to(delivery).as_posix(): {'sha256': file_digest(f)}
            for f in delivery.rglob('*')
            if f.is_file()
        }
        for path, original in self.originals.items():
            files[path]['original'] = original
        (delivery / 'delivery.json').write_text(json.dumps(files, ensure_ascii=False), 'utf8')
