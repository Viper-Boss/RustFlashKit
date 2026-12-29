# SPDX-License-Identifier: GPL-3.0-only
import codecs
import copy
import csv
import json

import pytest

from usbtool import fleet, health


@pytest.fixture
def generate(tmp_path, disk, small_chunks):
    tag = b'UFI003_CT 20211210\0'
    disk.data[51220:51220 + len(tag)] = tag

    def run(mismatch=False, chip_ok=True, serial='private-serial'):
        disk.sector_reads.clear()
        disk.flaky = {1300: {2}, 1600: {2}} if mismatch else {}
        folder = tmp_path / ('fixture-' + str(len(list(tmp_path.iterdir()))))
        folder.mkdir()
        return health.run(disk.read, folder, 'A1', 'lot', {'chip_ok': chip_ok, 'serial': serial},
                          log=lambda _: None)
    return run


def save(base, name, report, **changes):
    folder = base / name
    folder.mkdir(parents=True)
    health.save_report(folder, dict(report, **changes))
    return folder


def test_no_records_no_device_and_no_created_directory(tmp_path):
    base = tmp_path / 'uninitialized'
    result = fleet.summarize(base, ['X10', 'X2'])
    assert result['rows'] == [] and result['missing'] == ['X2', 'X10']
    assert result['skipped'] == result['reports'] == sum(result['counts'].values()) == 0
    assert not base.exists()
    with pytest.raises(ValueError, match='编号'):
        fleet.summarize(base, ['../B1'])


def test_latest_incomplete_separate_from_complete_even_across_utc_offsets(local_dir, generate):
    base = local_dir / 'health'
    save(base, 'newer-name', generate(), created='2026-11-05T09:30:00+08:00')
    save(base, 'older-name', health.new_report('A1', 'lot'), created='2026-11-05T02:00:00+00:00',
         error='private failure')
    result = fleet.summarize()
    assert result['counts'] == {'read_stable': 0, 'read_mismatch': 0, 'needs_review': 0, 'incomplete': 1}
    row, = result['rows']
    assert row['attempts'] == result['reports'] == 2
    assert row['status'] == 'incomplete' and row['completed_passes'] == 0 and row['disk_bytes'] == 0
    assert row['gpt_unchanged'] is None and row['family'] == ''
    assert row['last_complete']['status'] == 'read_stable'
    assert row['last_complete'] == row['history'][1]
    assert '未完成' in ' '.join(row['warnings'])


def test_incomplete_only_no_last_complete(local_dir):
    save(local_dir, 'one', health.new_report('A1'))
    row, = fleet.summarize(local_dir)['rows']
    assert row['last_complete'] is None and row['attempts'] == 1
    assert row['status'] == 'incomplete' and row['warnings'] == []


def test_incomplete_after_two_reads_does_not_claim_verified_gpt(local_dir, generate):
    report = generate()
    del report['gpt_unchanged']
    save(local_dir, 'one', report, status='incomplete', read_consistent=None)
    row, = fleet.summarize(local_dir)['rows']
    assert row['completed_passes'] == 2 and row['gpt_unchanged'] is None
    assert row['status'] == 'incomplete' and row['last_complete'] is None


def test_oversized_reports_skipped_and_unusual_folder_names_do_not_break_order(local_dir, monkeypatch):
    save(local_dir, '²', health.new_report('A1'))
    folder = local_dir / 'large'
    folder.mkdir()
    monkeypatch.setattr(fleet, 'MAX_REPORT_BYTES', 4096)
    (folder / 'report.json').write_text(json.dumps(health.new_report('B1')) + ' ' * 4096, encoding='utf-8')
    result = fleet.summarize(local_dir)
    assert result['reports'] == result['skipped'] == 1
    assert result['rows'][0]['label'] == 'A1'


def test_mismatches_map_block_intersections_and_repeat_only_for_same_serial(local_dir, generate):
    report = generate(mismatch=True)
    save(local_dir, 'first', report, created='2026-12-01T09:00:00+08:00')
    save(local_dir, 'second', report, created='2026-12-01T11:00:00+08:00', batch='other lot')
    row, = fleet.summarize(local_dir)['rows']
    assert row['mismatch_count'] == row['repeated_count'] == 2
    assert [block['repeated'] for block in row['history'][1]['ranges']] == [False, False]
    assert row['ranges'] == [
        {'first_sector': 1200, 'sectors': 300, 'partitions': ['modemst1', 'boot'], 'repeated': True},
        {'first_sector': 1500, 'sectors': 300, 'partitions': ['boot', 'rootfs'], 'repeated': True},
    ]
    assert row['partitions'] == ['modemst1', 'boot', 'rootfs']
    assert '不同批次' in ' '.join(row['warnings'])
    save(local_dir, 'third', report, created='2026-12-01T12:00:00+08:00', device={'chip_ok': True, 'serial': 'other'})
    row, = fleet.summarize(local_dir)['rows']
    assert row['repeated_count'] == 0 and '不同芯片' in ' '.join(row['warnings'])


def test_selection_keeps_identity_warnings_across_unselected_labels(local_dir, generate):
    report = generate()
    for label in ('B2', 'B10', 'A1'):
        save(local_dir, label, report, label=label)
    selected = fleet.summarize(local_dir, ['B10', 'B2', 'unknown', 'B10'])
    assert [row['label'] for row in selected['rows']] == ['B2', 'B10']
    assert selected['missing'] == ['unknown'] and selected['reports'] == 2
    single, = fleet.summarize(local_dir, 'A1')['rows']
    assert '其他编号' in ' '.join(single['warnings'])
    assert fleet.summarize(local_dir, [])['rows'] == []


@pytest.mark.parametrize('serial', (None, '', '00000000', 'unknown', '0x0000'))
def test_missing_serial_does_not_merge_or_mark_repeated(local_dir, generate, serial):
    report = generate(mismatch=True, serial=serial)
    for n, label in enumerate(('A1', 'A1', 'B2')):
        save(local_dir, str(n), report, label=label)
    for row in fleet.summarize(local_dir)['rows']:
        assert row['warnings'] == [] and row['repeated_count'] == 0


def test_status_counts_follow_newest_report_but_retain_warnings(local_dir, generate):
    save(local_dir, 'A1-first', generate(mismatch=True), created='2026-12-01T10:00:00+08:00')
    save(local_dir, 'A1-last', generate(), created='2026-12-01T11:00:00+08:00')
    save(local_dir, 'A2', generate(chip_ok=None, serial=None), label='A2')
    save(local_dir, 'A3', generate(serial='third'), label='A3', read_consistent=False,
         gpt_unchanged=False, status='read_mismatch')
    summary = fleet.summarize(local_dir)
    assert summary['counts'] == {'read_stable': 1, 'read_mismatch': 1, 'needs_review': 1, 'incomplete': 0}
    first, _, last = summary['rows']
    assert '历史检测' in ' '.join(first['warnings'])
    assert last['mismatch_count'] == 0 and 'GPT' in ' '.join(last['warnings'])


def test_malformed_or_contradictory_reports_skipped_not_passed(local_dir, generate):
    valid = generate()
    bad_chunks = copy.deepcopy(valid)
    bad_chunks['passes'][1]['chunks'][0]['first_sector'] = 1
    missing = copy.deepcopy(valid)
    del missing['gpt_unchanged']
    invalid = [
        [], None, {}, bad_chunks, missing, dict(valid, label='..'), dict(valid, device=None),
        dict(valid, status='unexpected'), dict(valid, board={'family': None}), dict(valid, gpt_unchanged=False),
        dict(valid, completed_passes=1), dict(valid, bytes_read=0), dict(valid, created='bad'),
        dict(valid, read_consistent=False), dict(valid, elapsed_seconds=float('nan')),
        dict(valid, mismatch_ranges=[{'first_sector': 20, 'sectors': 1}]), dict(valid, error='partial'),
    ]
    for i, item in enumerate(invalid):
        folder = local_dir / str(i)
        folder.mkdir(parents=True)
        (folder / 'report.json').write_text(json.dumps(item), encoding='utf-8')
    broken = local_dir / 'broken'
    broken.mkdir()
    (broken / 'report.json').write_bytes(b'\xff{')
    save(local_dir, 'valid', valid)
    summary = fleet.summarize(local_dir)
    assert summary['reports'] == summary['counts']['read_stable'] == 1
    assert summary['skipped'] == len(invalid) + 1


@pytest.mark.parametrize('value', ('=1+1', '@SUM(1,2)', '+42', '   -23', '\t\r=2', '\ufeff＝1', '\x00  @test'))
def test_csv_excel_safe_bom_private_and_exclusive_create(tmp_path, local_dir, generate, value):
    valid = generate(mismatch=True)
    save(local_dir, 'first', valid, batch=value, warnings=['sensitive note'])
    save(local_dir, 'second', health.new_report('B3'), error='private failure C:/users')
    summary = fleet.summarize(local_dir)
    target = tmp_path / 'output.csv'
    assert fleet.export_csv(summary, target) == target
    raw = target.read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    for private in ('private-serial', 'private failure', 'sensitive note', 'C:/users', str(local_dir),
                    valid['layout']['gpt_sha256'], valid['passes'][0]['sha256']):
        assert private not in raw.decode('utf-8-sig') and private not in json.dumps(summary, ensure_ascii=False)
    with target.open(encoding='utf-8-sig', newline='') as stream:
        a, b = list(csv.DictReader(stream))
        assert a['批次'].startswith("'") and a['差异块数'] == '2' and a['最近结果'] == '读取不一致'
        assert b['最近结果'] == '未完成' and not b['最近完整结果']
    with pytest.raises(FileExistsError):
        fleet.export_csv(summary, target)
    assert target.read_bytes() == raw
