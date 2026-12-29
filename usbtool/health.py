# SPDX-License-Identifier: GPL-3.0-only
"""逐机存储体检：全用户区读两遍，只保存摘要和报告，不保存设备内容。"""
import datetime
import hashlib
import json
import os
import pathlib
import re
import time

from . import __version__, backup, board_id, gpt, paths

LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z')
LIMITATIONS = [
    '只检查 eMMC 用户区读取一致性，不测试写入能力、boot0/boot1 或 RPMB。',
    '两遍一致不代表没有坏块、寿命充足或今后不会故障；不直接诊断 eMMC 老化。',
    '基带标签反映固件，不保证物理板型；Wi-Fi、SIM、联网、通话、GPS、温度需开机另测。',
    '本报告不是备份，不可用于刷机恢复；未读取 eMMC 寿命字段。',
]


def validate_label(label):
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        raise ValueError('编号限 1–32 位英文字母、数字、横线、下划线，首位为字母或数字（例如 A1、B1）')
    return label


def reports_dir():
    return paths.local_dir() / 'health'


def save_report(folder, report):
    path = pathlib.Path(folder) / 'report.json'
    partial = path.with_suffix('.json.partial')
    with open(partial, 'w', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    paths.replace_local_report(partial, path)
    return path


def new_report(label, batch='', device=None):
    validate_label(label)
    return {
        'format': 1, 'kind': 'usbtool-health', 'tool_version': __version__,
        'created': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
        'label': label, 'batch': batch, 'device': device or {},
        'status': 'incomplete', 'read_consistent': None, 'read_only': True,
        'completed_passes': 0, 'bytes_read': 0, 'warnings': [], 'limitations': LIMITATIONS,
        'passes': [], 'mismatch_ranges': [],
    }


def run(reader, folder, label, batch='', device=None, progress=None, on_disk_sectors=None, log=print,
        initial_report=None):
    """reader 只有只读入口。失败/中断前落盘状态为 incomplete，不能被判为通过。"""
    validate_label(label)
    folder = pathlib.Path(folder)
    if initial_report is None:
        if any(folder.iterdir()):
            raise ValueError('体检目录必须为空，不覆盖已有报告')
        report = new_report(label, batch, device)
    else:
        if set(p.name for p in folder.iterdir()) != {'report.json'} or \
                initial_report.get('label') != label or initial_report.get('status') != 'incomplete':
            raise ValueError('预建体检报告与任务不符，不覆盖已有报告')
        report = initial_report
        report['device'] = device or {}
    save_report(folder, report)
    started = time.monotonic()
    try:
        layout, primary, secondary = backup.read_layout(reader, on_disk_sectors)
        report['layout'] = layout
        report['board'] = board_id.identify(reader, layout, progress)
        if (device or {}).get('chip_ok') is not True:
            report['warnings'].append('本次未核对到 MSM8916 芯片，请拔插后重新进入 9008 核对。')
        if report['board']['family'] is None:
            report['warnings'].append('型号标签未确认：' + (report['board'].get('note') or '未知'))
        save_report(folder, report)
        sectors = layout['disk_sectors']
        chunk_sectors = backup.CHUNK_SECTORS
        first_hashes = []
        for pass_index in range(2):
            whole = hashlib.sha256()
            done = 0
            chunks = []
            log(f'{label}：全盘第 {pass_index + 1}/2 遍，{layout["disk_bytes"]} 字节（只读）')
            while done < sectors:
                count = min(chunk_sectors, sectors - done)
                data = backup.checked_read(reader, done, count)
                whole.update(data)
                digest = hashlib.sha256(data).hexdigest()
                row = {'first_sector': done, 'sectors': count, 'sha256': digest}
                chunks.append(row)
                if pass_index == 0:
                    first_hashes.append(digest)
                elif digest != first_hashes[len(chunks) - 1]:
                    report['mismatch_ranges'].append({
                        'first_sector': done, 'sectors': count,
                        'sha256_read1': first_hashes[len(chunks) - 1], 'sha256_read2': digest,
                    })
                # 独立读取的 GPT 必须与两遍全盘中的相应字节都一致。
                for first, expected in ((0, primary), (sectors - gpt.BACKUP_SECTORS, secondary)):
                    left, right = max(done, first), min(done + count, first + len(expected) // gpt.SECTOR)
                    if left < right and data[(left - done) * gpt.SECTOR:(right - done) * gpt.SECTOR] != \
                            expected[(left - first) * gpt.SECTOR:(right - first) * gpt.SECTOR]:
                        report['gpt_changed'] = True
                done += count
                report['bytes_read'] += len(data)
                if progress:
                    progress(f'{label} 全盘两遍读取', pass_index * sectors + done, 2 * sectors)
            report['passes'].append({'sha256': whole.hexdigest(), 'sectors': done, 'chunks': chunks})
            report['completed_passes'] += 1
            save_report(folder, report)
        _layout, end_primary, end_secondary = backup.read_layout(reader, on_disk_sectors)
        report['gpt_unchanged'] = not report.get('gpt_changed', False) and \
            primary == end_primary and secondary == end_secondary
        report['read_consistent'] = report['gpt_unchanged'] and not report['mismatch_ranges'] and \
            report['passes'][0]['sha256'] == report['passes'][1]['sha256']
        report['status'] = ('needs_review' if report['warnings'] else 'read_stable') \
            if report['read_consistent'] else 'read_mismatch'
        if not report['read_consistent']:
            report['warnings'].append('读取出现差异；可能涉及设备、供电、USB 线/接口或加载器，不能直接归因为 eMMC 老化。')
    except Exception as err:
        report['error'] = str(err)
        raise
    finally:
        report['elapsed_seconds'] = round(time.monotonic() - started, 2)
        save_report(folder, report)
    return report


def format_report(report):
    names = {'incomplete': '未完成', 'read_stable': '本次全盘两遍读取一致',
             'read_mismatch': '读取不一致，需排查', 'needs_review': '两遍读取一致，身份信息待核对'}
    lines = [f'编号：{report["label"]}  批次：{report.get("batch", "")}',
             f'结果：{names.get(report["status"], report["status"])}',
             f'完整读取：{report["completed_passes"]}/2 遍；耗时 {report.get("elapsed_seconds", 0)} 秒']
    if report.get('board'):
        lines.append('型号标签：' + board_id.describe(report['board']))
    if report.get('layout'):
        lines.append(f'用户区容量：{report["layout"]["disk_bytes"]} 字节')
    if report['mismatch_ranges']:
        lines.append(f'两遍不同的读取块：{len(report["mismatch_ranges"])} 个（块范围不是坏扇区精确位置）')
    lines.extend('提示：' + w for w in report.get('warnings', []))
    if report.get('error'):
        lines.append('错误：' + report['error'])
    lines.extend('范围：' + line for line in report['limitations'])
    return '\n'.join(lines)


def latest_reports(base=None):
    """同一编号可复测，清单显示最新一份；保留全部历史文件。"""
    latest = {}
    for path in sorted(pathlib.Path(base or reports_dir()).glob('*/report.json')):
        try:
            report = json.loads(path.read_text(encoding='utf-8'))
            if report.get('kind') != 'usbtool-health' or not LABEL.fullmatch(report.get('label', '')):
                continue
            report['report_path'] = str(path)
            previous = latest.get(report['label'])
            if previous is None or report['created'] >= previous['created']:
                latest[report['label']] = report
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(latest.values(), key=lambda r: (r.get('batch', ''), r['label']))
