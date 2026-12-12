"""Put a verified map-table edit into an existing LaTale offline delivery."""

import argparse
import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from game_plugins.latale.formats import (
    OUTPUT_ENCODING, file_digest, ldt_layout, ldt_string_spans, replace_text, text_cells, verify_ldt_rewrite,
)
from game_plugins.latale.preview_build import assemble_game_preview, read_report
from game_plugins.latale.workspace import write_json

from game_plugins.latale.legacy import Latale, cell_key, latale_table
from .workspace import Workspace


MAP_TABLE = 'DATA/LDT/MAP_INFO.LDT'


def build_preview(workspace, resource, baseline, target):
    if target.exists():
        raise ValueError('请使用新的测试包输出目录')
    plugin, source_row, values = workspace.export_inputs(resource)
    if not isinstance(plugin, Latale):
        raise ValueError('请选择彩虹岛资源')
    release = baseline.parent
    source = read_report(release / 'source-verification.json')
    report = read_report(baseline / 'validation.json')
    if (report['clientVersion'] != source['clientVersion']
            or report['sourceSha256'] != source['plaintextSha256']
            or any(report.get(key) != 0 for key in ('pendingTexts', 'formatFailures', 'structureFailures'))):
        raise ValueError('请选择与目标版本匹配且已通过验收的文本交付目录')
    plain = release / 'ROWID-plain.SPF'
    if file_digest(plain) != source['plaintextSha256']:
        raise ValueError('原版 ROWID-plain.SPF 指纹不匹配')
    table, original = latale_table(source_row['name'], source_row['content'])
    if table.upper() != 'MAP_INFO.LDT' or original != latale_table(plain.name, plain.read_bytes())[1]:
        raise ValueError('导入的地图表与目标版本原件不一致')
    baseline_table = baseline / 'LDT' / MAP_TABLE
    if file_digest(baseline_table) != report['ldtSha256'][MAP_TABLE]:
        raise ValueError('交付目录的地图表指纹不匹配')
    before = baseline_table.read_bytes()
    layout = ldt_layout(original)
    base_values = {}
    for a, b in zip(ldt_string_spans(original, layout), ldt_string_spans(before, layout), strict=True):
        old = original[a[3] + 2:a[4]]
        new = before[b[3] + 2:b[4]]
        if old != new:
            base_values[(a[0], a[2])] = new.decode(OUTPUT_ENCODING)
    verify_ldt_rewrite(original, before, base_values)

    cells = list(text_cells(original))
    for cell in cells:
        if cell_key(cell) in values:
            base_values[(cell.row, cell.column)] = values[cell_key(cell)]
    known = {(c.row, c.column) for c in cells}
    if not base_values.keys() <= known:
        raise ValueError('交付地图表含有额外的已修改字段，请先检查验收基线')
    output, _ = replace_text(original, ((c, base_values[(c.row, c.column)]) for c in cells
                                        if (c.row, c.column) in base_values))
    verify_ldt_rewrite(original, output, base_values)
    with TemporaryDirectory(prefix='translator-delivery-') as directory:
        staging = Path(directory)
        shutil.copytree(baseline / 'LDT', staging / 'LDT')
        (staging / 'LDT' / MAP_TABLE).write_bytes(output)
        report['ldtSha256'][MAP_TABLE] = hashlib.sha256(output).hexdigest()
        report.pop('ldtFingerprint', None)
        write_json(staging / 'validation.json', report)
        return assemble_game_preview(release, target, staging, False, ())


def main():
    parser = argparse.ArgumentParser(description='生成彩虹岛游戏内测试包')
    parser.add_argument('workspace', type=Path, help='通用工作台 SQLite 文件')
    parser.add_argument('resource', help='已导入地图表的资源 ID')
    parser.add_argument('baseline', type=Path, help='旧工作台已验收的完整文本交付目录')
    parser.add_argument('target', type=Path, help='新的输出目录')
    args = parser.parse_args()
    print(build_preview(Workspace(args.workspace.resolve(strict=True)), args.resource,
                        args.baseline.resolve(strict=True), args.target.resolve()))


if __name__ == '__main__':
    main()
