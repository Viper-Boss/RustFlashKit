# SPDX-License-Identifier: GPL-3.0-only
"""离线体检汇总。按实物编号统计，序列号仅在内存中用于提示，不推断独立设备数。"""
import csv
import datetime
import json
import math
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from . import board_id, gpt, health

STATUS_TEXT = {
    'read_stable': '读取一致',
    'read_mismatch': '读取不一致',
    'needs_review': '身份待核对',
    'incomplete': '未完成',
}
_SHA256 = re.compile('[0-9a-f]{64}')
# 桌面首页也会扫描本地历史，避免误把大镜像载入内存。实测 8 GB 检测报告不足 1 MiB。
MAX_REPORT_BYTES = 16 << 20


def _require(ok):
    if not ok:
        raise ValueError('体检报告缺少必要字段或记录相互矛盾')


def _order(label):
    return [int(s) if i % 2 else s.casefold() for i, s in enumerate(re.split('([0-9]+)', label))]


def _display(value):
    return ''.join(c for c in ' '.join(value.split()) if not unicodedata.category(c).startswith('C'))


def _span(item, limit):
    start, size = item['first_sector'], item['sectors']
    _require(type(start) is int and type(size) is int and 0 <= start < start + size <= limit)
    return start, size


def _check_complete(report, sectors):
    """验证两遍覆盖和差异记录的一致性。不读取原盘，无法重算摘要。"""
    _require(report['completed_passes'] == 2 and report['bytes_read'] == 2 * sectors * gpt.SECTOR)
    reads = report['passes']
    for one in reads:
        _require(one['sectors'] == sectors and _SHA256.fullmatch(one['sha256']))
        end = 0
        for block in one['chunks']:
            start, size = _span(block, sectors)
            _require(start == end and _SHA256.fullmatch(block['sha256']))
            end += size
        _require(end == sectors)
    a, b = reads
    different = []
    for first, second in zip(a['chunks'], b['chunks'], strict=True):
        _require(_span(first, sectors) == _span(second, sectors))
        if first['sha256'] != second['sha256']:
            different.append((*_span(first, sectors), first['sha256'], second['sha256']))
    _require(different == [(*_span(m, sectors), m['sha256_read1'], m['sha256_read2'])
                           for m in report['mismatch_ranges']])
    _require(type(report['gpt_unchanged']) is bool and not (report['gpt_unchanged'] and report.get('gpt_changed')))
    consistent = report['gpt_unchanged'] and not different and a['sha256'] == b['sha256']
    _require(report['read_consistent'] is consistent and (report['status'] != 'read_mismatch') == consistent)


def _parse(report):
    """只保留显示字段。调用方不会收到原始错误、路径、身份、分区表或镜像摘要。"""
    _require(report['kind'] == 'usbtool-health' and type(report['format']) is int and report['format'] == 1
             and report['read_only'] is True and report['status'] in STATUS_TEXT)
    label = health.validate_label(report['label'])
    batch = report['batch']
    _require(isinstance(batch, str) and len(batch) <= 64)
    batch = _display(batch)
    created = datetime.datetime.fromisoformat(report['created'])
    _require(created.tzinfo is not None)
    elapsed = report.get('elapsed_seconds', 0)
    _require(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0)
    passes = report['completed_passes']
    _require(type(passes) is int and 0 <= passes <= 2 and isinstance(report['passes'], list)
             and len(report['passes']) == passes and isinstance(report['mismatch_ranges'], list))
    board, device = report.get('board', {}), report['device']
    family = board.get('family')
    _require(family is None or family in dict(board_id.FAMILIES).values())
    serial = device.get('serial')
    _require(serial is None or type(serial) in (str, int))
    serial = str(serial or '').strip().lower()
    if serial in ('none', 'n/a', 'unknown') or not serial.removeprefix('0x').strip('0'):
        serial = ''

    layout = report.get('layout', {})
    sectors = layout.get('disk_sectors', 0)
    _require(type(sectors) is int and sectors >= 0)
    partitions = []
    if layout:
        _require(sectors > 0 and layout['disk_bytes'] == sectors * gpt.SECTOR
                 and isinstance(layout['partitions'], list) and len(layout['partitions']) <= 128)
        for part in layout['partitions']:
            start, size = _span(part, sectors)
            name = part['name']
            _require(isinstance(name, str) and 0 < len(name) <= 36)
            partitions.append((start, start + size, _display(name) or '未命名分区'))
        partitions.sort()
        _require(all(p[1] <= q[0] for p, q in zip(partitions, partitions[1:])))
    if report['status'] != 'incomplete':
        _require(sectors and 'family' in board and not report.get('error') and not report.get('cancelled'))
        _check_complete(report, sectors)
        if report['status'] == 'read_stable':
            _require(family and device.get('chip_ok') is True and not report.get('warnings'))
    ranges, touched = [], {}
    for block in report['mismatch_ranges']:
        start, size = _span(block, sectors)
        names = [name for first, end, name in partitions if first < start + size and start < end]
        touched.update(dict.fromkeys(names))
        ranges.append({'first_sector': start, 'sectors': size, 'partitions': names, 'repeated': False})
    entry = {
        'label': label, 'batch': batch, 'status': report['status'], 'created': report['created'],
        'family': family or '', 'disk_bytes': sectors * gpt.SECTOR, 'elapsed_seconds': float(elapsed),
        'completed_passes': passes, 'gpt_unchanged': report.get('gpt_unchanged') if report['status'] != 'incomplete' else None,
        'mismatch_count': len(ranges), 'partitions': list(touched), 'ranges': ranges,
    }
    return created, serial, entry


def _summarize_label(records, by_serial):
    history, seen = [], defaultdict(set)
    serials = set()
    for _, serial, entry in sorted(records, key=lambda record: record[0]):
        history.append(entry)
        if serial:
            serials.add(serial)
        if not serial or entry['status'] == 'incomplete':
            continue
        previous = seen[serial, entry['disk_bytes']]
        for block in entry['ranges']:
            span = block['first_sector'], block['sectors']
            block['repeated'] = span in previous
            previous.add(span)
    history.reverse()
    latest = history[0]
    last_complete = next((h for h in history if h['status'] != 'incomplete'), None)
    warnings = []
    if len(serials) > 1:
        warnings.append('同一编号出现不同芯片序号，请核对实物。')
    if any(len(by_serial[s]) > 1 for s in serials):
        warnings.append('同一芯片序号还出现在其他编号下，请核对是否重复登记。')
    if len({h['batch'] for h in history if h['batch']}) > 1:
        warnings.append('同一编号曾登记不同批次。')
    if len({h['family'] for h in history if h['family']}) > 1:
        warnings.append('同一编号出现不同固件标签。')
    if len({h['disk_bytes'] for h in history if h['disk_bytes']}) > 1:
        warnings.append('同一编号出现不同用户区容量，请核对实物。')
    if latest['status'] == 'incomplete' and last_complete:
        warnings.append('最近一次未完成，历史结果仅供参考。')
    if latest['status'] != 'read_mismatch' and any(h['status'] == 'read_mismatch' for h in history):
        warnings.append('历史检测出现过读取差异。')
    if latest['gpt_unchanged'] is False:
        warnings.append('本次检测前后 GPT 不一致。')
    return dict(latest, attempts=len(history), last_complete=last_complete, history=history, warnings=warnings,
                repeated_count=sum(block['repeated'] for block in latest['ranges']))


def summarize(base=None, labels=None):
    """汇总每个编号的最新结果与历史。筛选仍核对全部编号的重复身份，不合并实物。"""
    if isinstance(labels, str):
        labels = [labels]
    wanted = None if labels is None else {health.validate_label(s) for s in labels}
    groups, by_serial = defaultdict(list), defaultdict(set)
    skipped = 0
    for path in sorted(Path(base or health.reports_dir()).glob('*/report.json'), key=lambda p: _order(p.parent.name)):
        try:
            with path.open('rb') as stream:
                raw = stream.read(MAX_REPORT_BYTES + 1)
            _require(len(raw) <= MAX_REPORT_BYTES)
            created, serial, entry = _parse(json.loads(raw.decode('utf-8')))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            skipped += 1
            continue
        label = entry['label']
        if serial:
            by_serial[serial].add(label)
        if wanted is None or label in wanted:
            groups[label].append((created, serial, entry))
    rows = [_summarize_label(groups[label], by_serial) for label in sorted(groups, key=_order)]
    counts = dict.fromkeys(STATUS_TEXT, 0)
    for row in rows:
        counts[row['status']] += 1
    return {'rows': rows, 'counts': counts, 'reports': sum(row['attempts'] for row in rows),
            'skipped': skipped, 'missing': sorted((wanted or set()) - groups.keys(), key=_order)}


def _cell(value):
    """CSV 引号无法阻止 Excel 解释公式。去掉控制字符并对危险前缀强制文本。"""
    text = _display(str(value))
    return "'" + text if unicodedata.normalize('NFKC', text).lstrip().startswith(('=', '+', '-', '@')) else text


def export_csv(summary, path):
    """仅导出固定列及本模块生成的提醒。已有文件一律保留。"""
    target = Path(path)
    with target.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['实物编号', '批次', '固件型号', '最近检测时间', '最近结果', '完成遍数', '用户区字节数',
                         '用时（秒）', 'GPT 前后一致', '差异块数', '重复差异块数', '差异块涉及分区',
                         '记录次数', '最近完整检测时间', '最近完整结果', '核对提醒'])
        for row in summary['rows']:
            last = row['last_complete']
            writer.writerow(map(_cell, [
                row['label'], row['batch'], row['family'], row['created'], STATUS_TEXT[row['status']],
                row['completed_passes'], row['disk_bytes'] or '', row['elapsed_seconds'],
                {True: '是', False: '否', None: ''}[row['gpt_unchanged']], row['mismatch_count'],
                row['repeated_count'], '、'.join(row['partitions']), row['attempts'],
                last['created'] if last else '', STATUS_TEXT[last['status']] if last else '', ' '.join(row['warnings']),
            ]))
    return target
