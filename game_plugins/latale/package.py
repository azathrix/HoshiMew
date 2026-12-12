from dataclasses import asdict
import json
from pathlib import Path

from ..resources import Delivery, file_digest
from .adapter import source_file
from .game_preview import spf_header
from .spf import overlay


class LataleDelivery(Delivery):
    def __init__(self):
        super().__init__()
        self.overlays = {}

    def write_text(self, asset, reader, source, previous, values):
        if asset['reader'] == 'ldt':
            path = asset['path']
            self.add(asset, path, reader.write_table(path, source, values))
        else:
            super().write_text(asset, reader, source, previous, values)

    def add(self, asset, path, data):
        if asset['container'].lower().endswith('.spf'):
            self.collect(self.overlays, path.upper(), data)
        else:
            super().add(asset, path, data)

    def publish(self, delivery, cfg, fingerprints, progress):
        super().publish(delivery, cfg, fingerprints, progress)
        if not self.overlays:
            return
        root = Path(cfg['source'])
        cvoice = next((name for name in fingerprints if name.casefold() == 'cvoice.spf'), 'CVOICE.SPF')
        official = source_file(cvoice, root / cvoice)
        if not official.is_file() or file_digest(official) != fingerprints.get(cvoice):
            raise ValueError('构建需要扫描时对应的 CVOICE.SPF，请选择含原版 CVOICE.SPF 的游戏目录并扫描')
        archive = delivery / 'CVOICE.SPF'
        progress(current='打包并回读 CVOICE.SPF')
        overlay(official, archive, self.overlays)
        required = {'CVOICE.SPF', 'ROWID.SPF', 'BARY.SPF'}
        installed = {n.upper(): h for n, h in fingerprints.items() if n.upper() in required}
        if installed.keys() == required:
            (delivery / 'validation.json').write_text(
                json.dumps(
                    dict(
                        originalHeader=asdict(spf_header(official)),
                        previewHeader=asdict(spf_header(archive)),
                        previewSha256=file_digest(archive),
                        installedSha256=installed,
                    )
                ),
                'utf8',
            )
