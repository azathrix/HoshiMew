"""Ship only original LaTale button transcriptions, without artwork or translated text."""

import json
import re
import sys
from functools import lru_cache
from pathlib import Path


def index():
    source = (
        Path(__file__).resolve().parents[1]
        / 'game_plugins/latale/data/releases/359.1326/images/image-patch-plan.json'
    )
    if not source.is_file():
        return {}
    result = {}
    for asset in json.loads(source.read_text('utf-8-sig'))['assets']:
        if 'BUTTON' not in asset['file'].upper():
            continue
        labels = [
            {'box': label['box'], 'ko': label['ko']}
            for label in asset['labels']
            if re.fullmatch(r'[가-힣 0-9A-Za-z]+', label.get('ko') or '')
        ]
        if labels:
            result[asset['sourceSha256']] = labels
    return result


@lru_cache(maxsize=1)
def known_buttons():
    if getattr(sys, 'frozen', False):
        path = Path(sys._MEIPASS) / 'spf-tools/button-text.json'
        return json.loads(path.read_text('utf-8')) if path.is_file() else {}
    return index()


if __name__ == '__main__':
    Path(sys.argv[1]).write_text(json.dumps(index(), ensure_ascii=False), encoding='utf-8')
