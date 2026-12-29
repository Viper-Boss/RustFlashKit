# SPDX-License-Identifier: GPL-3.0-only
import json
from types import SimpleNamespace

import pytest

from usbtool import backup, cli, detect, edl_link, health, paths, worker
from test_worker_detect import FakeLink, events


@pytest.fixture
def stick(disk):
    tag = b'UFI003_CT 20211210\0'
    offset = 100 * 512 + 20
    disk.data[offset:offset + len(tag)] = tag
    return disk


def run(stick, tmp_path, **kwargs):
    folder = backup.new_backup_dir(tmp_path / 'reports')
    report = health.run(stick.read, folder, 'A1', 'UFI003', {'chip_ok': True}, log=lambda m: None, **kwargs)
    return report, folder


def test_full_two_passes_cover_every_sector_without_images(stick, tmp_path, small_chunks):
    report, folder = run(stick, tmp_path)
    assert report['status'] == 'read_stable' and report['read_consistent'] is True
    assert report['completed_passes'] == 2 and report['bytes_read'] == len(stick.data) * 2
    assert report['gpt_unchanged'] and report['board']['family'] == 'UFI003'
    for p in report['passes']:
        assert p['sectors'] == len(stick.data) // 512
        assert p['chunks'][0]['first_sector'] == 0
        assert sum(c['sectors'] for c in p['chunks']) == len(stick.data) // 512
        assert all(a['first_sector'] + a['sectors'] == b['first_sector']
                   for a, b in zip(p['chunks'], p['chunks'][1:]))
    assert [p.name for p in folder.iterdir()] == ['report.json']
    assert json.loads((folder / 'report.json').read_text(encoding='utf-8'))['status'] == 'read_stable'


def test_second_pass_bit_flip_reports_range_without_claiming_bad_sector(stick, tmp_path, small_chunks):
    stick.flaky = {2000: {2}}
    report, _ = run(stick, tmp_path)
    assert report['status'] == 'read_mismatch' and report['read_consistent'] is False
    mismatch, = report['mismatch_ranges']
    assert mismatch['first_sector'] <= 2000 < mismatch['first_sector'] + mismatch['sectors']
    assert '不是坏扇区精确位置' in health.format_report(report)


def test_io_error_leaves_incomplete_report(stick, tmp_path):
    folder = backup.new_backup_dir(tmp_path / 'reports')
    stick.short = True
    with pytest.raises(backup.BackupError):
        health.run(stick.read, folder, 'B1', device={'chip_ok': True}, log=lambda m: None)
    report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    assert report['status'] == 'incomplete' and report['read_consistent'] is None
    assert report['completed_passes'] == 0 and 'error' in report


def test_unknown_board_never_counts_as_fully_checked(disk, tmp_path):
    report, _ = run(disk, tmp_path)
    assert report['read_consistent'] and report['status'] == 'needs_review'


def test_changed_gpt_detected_even_when_both_full_passes_match(stick, tmp_path):
    original = stick.read
    # 初始 GPT 返回后，改变保护 MBR 字节（不会影响 GPT 的 CRC）。
    def read(start, count):
        result = original(start, count)
        if len(stick.reads) == 2:
            stick.data[0] ^= 1
        return result
    folder = backup.new_backup_dir(tmp_path / 'reports')
    report = health.run(read, folder, 'A1', device={'chip_ok': True}, log=lambda m: None)
    assert report['passes'][0]['sha256'] == report['passes'][1]['sha256']
    assert report['gpt_unchanged'] is False and report['status'] == 'read_mismatch'


def test_missing_chip_identity_does_not_claim_pass(stick, tmp_path):
    folder = backup.new_backup_dir(tmp_path / 'reports')
    report = health.run(stick.read, folder, 'A1', device={'chip_ok': None}, log=lambda m: None)
    assert report['read_consistent'] and report['status'] == 'needs_review'


@pytest.mark.parametrize('label', ['', '../A1', 'A/1', 'a' * 33, None])
def test_invalid_label_rejected_before_reading(label, stick, tmp_path):
    with pytest.raises(ValueError):
        health.run(stick.read, tmp_path, label)
    assert not stick.reads


def test_latest_incomplete_run_does_not_show_old_success(tmp_path):
    for name, created, status in [('old', '2026-11-15T10:00:00+08:00', 'read_stable'),
                                   ('new', '2026-11-15T11:00:00+08:00', 'incomplete')]:
        folder = tmp_path / name
        folder.mkdir()
        health.save_report(folder, {'kind': 'usbtool-health', 'label': 'A1', 'created': created, 'status': status})
    reports = health.latest_reports(tmp_path)
    assert len(reports) == 1 and reports[0]['status'] == 'incomplete'


def test_worker_health_never_resets(stick, tmp_path, capsys, local_dir):
    loader = tmp_path / 'loader.mbn'
    loader.write_bytes(b'test')
    link = FakeLink(stick)
    worker.run({'action': 'health', 'mode': 'usb', 'port': '1-2', 'label': 'A1', 'batch': 'UFI003',
                'loader': str(loader), 'allow_unknown_loader': True}, link_factory=lambda *a, **k: link)
    result, = [e for e in events(capsys) if e['type'] == 'result']
    assert result['action'] == 'health' and result['report']['status'] == 'read_stable'
    assert link.closed and link.resets == 0


def test_worker_refuses_auto_reset_before_opening_device():
    with pytest.raises(ValueError, match='不自动重启'):
        worker.validate_job({'action': 'health', 'mode': 'usb', 'label': 'A1', 'reset_after': True})


def test_worker_rechecks_single_device_before_loading(stick, tmp_path, monkeypatch):
    loader = tmp_path / 'loader.mbn'
    loader.write_bytes(b'test')
    monkeypatch.setattr(detect, 'detect', lambda: ([{'mode': 'usb', 'port': '1-2'}] * 2, []))
    with pytest.raises(ValueError, match='只连接一个'):
        worker.run({'action': 'health', 'mode': 'usb', 'port': '1-2', 'label': 'A1',
                    'loader': str(loader), 'allow_unknown_loader': True})
    assert not stick.reads


@pytest.mark.parametrize('candidates,port', [([], ''), ([{'port': '1-2'}] * 2, '1-2'), ([{'port': '1-3'}], '1-2')])
def test_usb_never_ignores_ambiguous_or_stale_selection(monkeypatch, candidates, port):
    monkeypatch.setattr(detect, 'usb_candidates', lambda: candidates)
    with pytest.raises(edl_link.LinkError, match='只接一个'):
        edl_link.require_single_usb(port)


def test_cli_bad_label_rejected_without_detection(monkeypatch):
    monkeypatch.setattr(detect, 'detect', lambda: pytest.fail('must validate before enumeration'))
    assert cli.main(['health', '--label', '../A1']) == 1


def test_wait_for_manual_replug_never_accepts_initial_device(monkeypatch):
    device = {'mode': 'serial', 'port': 'COM11'}
    samples = iter([([device], []), ([device], ['同时在 libusb 中看到 9008 设备，按 COM 口方式连接']),
                    ([], []), ([device], [])])
    monkeypatch.setattr(detect, 'detect', lambda: next(samples))
    monkeypatch.setattr(cli.time, 'sleep', lambda _: None)
    assert cli._wait_for_health_device() == device


def test_wait_timeout_never_connects(monkeypatch):
    monkeypatch.setattr(detect, 'detect', lambda: ([], []))
    with pytest.raises(ValueError, match='等待插入'):
        cli._wait_for_health_device(timeout=0)


@pytest.mark.parametrize('fail', [False, True])
def test_windows_serial_open_preserves_hello_and_restores_native_purge(fail):
    received = bytearray(b'Sahara Hello')
    flags_seen = []

    def purge(handle, flags):
        flags_seen.append(flags)
        if flags & 8:
            received.clear()
        return True

    win32 = SimpleNamespace(PurgeComm=purge, PURGE_RXCLEAR=8, PURGE_RXABORT=2)

    def connect():
        win32.PurgeComm('handle', 1 | 2 | 4 | 8)
        if fail:
            raise OSError('open failed')
        return True

    if fail:
        with pytest.raises(OSError, match='open failed'):
            edl_link.connect_preserving_rx(connect, win32)
    else:
        assert edl_link.connect_preserving_rx(connect, win32)
    assert received == b'Sahara Hello' and flags_seen == [1 | 4]
    assert win32.PurgeComm is purge


@pytest.mark.skipif(paths.os.name != 'nt', reason='Windows transient file sharing')
def test_report_replace_retries_only_local_file_access(monkeypatch):
    calls, delays = [], []

    def replace(source, target):
        calls.append((source, target))
        if len(calls) < 3:
            err = PermissionError('temporary sharing violation')
            err.winerror = 5
            raise err

    monkeypatch.setattr(paths.os, 'replace', replace)
    monkeypatch.setattr(paths.time, 'sleep', delays.append)
    paths.replace_local_report('source', 'target')
    assert len(calls) == 3 and delays == [0.01, 0.02]


def test_report_replace_does_not_hide_permanent_io_error(monkeypatch):
    def replace(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr(paths.os, 'replace', replace)
    monkeypatch.setattr(paths.time, 'sleep', lambda _: pytest.fail('must not retry unrelated IO'))
    with pytest.raises(OSError, match='disk unavailable'):
        paths.replace_local_report('source', 'target')


@pytest.mark.parametrize('serial', [False, True])
def test_bulk_read_uses_larger_host_buffer_and_restores_it(serial):
    cdc = SimpleNamespace(maxsize=512, is_serial=serial)
    seen = []
    link = edl_link.EdlLink.__new__(edl_link.EdlLink)
    link.client = SimpleNamespace(cdc=cdc)

    def read(*args, **kwargs):
        seen.append(cdc.maxsize)
        return SimpleNamespace(resp=True, data=b'A' * 1024)

    link.fh = SimpleNamespace(cmd_read_buffer=read)
    assert link.read(10, 2) == b'A' * 1024
    assert seen == [512 if serial else edl_link.USB_READ_BYTES] and cdc.maxsize == 512


def test_bulk_read_restores_buffer_on_failure():
    cdc = SimpleNamespace(maxsize=512, is_serial=False)
    link = edl_link.EdlLink.__new__(edl_link.EdlLink)
    link.client = SimpleNamespace(cdc=cdc)

    def read(*args, **kwargs):
        raise OSError('disconnected')

    link.fh = SimpleNamespace(cmd_read_buffer=read)
    with pytest.raises(OSError, match='disconnected'):
        link.read(10, 2)
    assert cdc.maxsize == 512


def test_connection_failure_is_recorded_before_factory_opens(tmp_path, local_dir):
    loader = tmp_path / 'loader.mbn'
    loader.write_bytes(b'test')

    def connect(*args, **kwargs):
        initial, = health.latest_reports(local_dir / 'health')
        assert initial['status'] == 'incomplete' and initial['completed_passes'] == 0
        err = edl_link.LinkError('USB disconnected')
        err.device = {'serial': 'fake-chip', 'chip_ok': True}
        raise err

    with pytest.raises(edl_link.LinkError, match='USB disconnected'):
        worker.run({'action': 'health', 'mode': 'usb', 'port': '1-2', 'label': 'B3',
                    'loader': str(loader), 'allow_unknown_loader': True}, link_factory=connect)
    report, = health.latest_reports(local_dir / 'health')
    assert report['status'] == 'incomplete' and report['read_consistent'] is None
    assert report['device']['serial'] == 'fake-chip' and report['error'] == 'USB disconnected'


@pytest.mark.parametrize('raises', [True, False])
def test_loader_failure_keeps_identity_and_closes_transport(raises):
    closed = []

    def start():
        if raises:
            raise TypeError("a bytes-like object is required, not 'str'")
        return 1

    link = edl_link.EdlLink.__new__(edl_link.EdlLink)
    link.client = SimpleNamespace(run=start, fh=None)
    link.device_info = lambda: {'serial': 'fake-chip', 'chip_ok': True}
    link.close = lambda: closed.append(True)
    with pytest.raises(edl_link.LinkError) as failure:
        link._start_client()
    assert closed == [True] and failure.value.device['serial'] == 'fake-chip'
    if raises:
        assert isinstance(failure.value.__cause__, TypeError)
        assert 'USB 是否留在主机' in str(failure.value)


def test_worker_read_mismatch_remains_mismatch(stick, tmp_path, capsys, local_dir):
    stick.flaky = {2000: {2}}
    loader = tmp_path / 'loader.mbn'
    loader.write_bytes(b'test')
    link = FakeLink(stick)
    worker.run({'action': 'health', 'mode': 'usb', 'port': '1-2', 'label': 'A1',
                'loader': str(loader), 'allow_unknown_loader': True}, link_factory=lambda *a, **k: link)
    result, = [e for e in events(capsys) if e['type'] == 'result']
    report, = health.latest_reports(local_dir / 'health')
    assert result['report']['status'] == report['status'] == 'read_mismatch'
    assert link.closed and link.resets == 0


def test_prepared_report_cannot_overwrite_unrelated_directory(stick, tmp_path):
    folder = backup.new_backup_dir(tmp_path / 'reports')
    initial = health.new_report('A1')
    health.save_report(folder, initial)
    (folder / 'keep.txt').write_text('keep', encoding='utf-8')
    with pytest.raises(ValueError, match='不覆盖'):
        health.run(stick.read, folder, 'A1', initial_report=initial)
    assert not stick.reads and (folder / 'keep.txt').read_text() == 'keep'
