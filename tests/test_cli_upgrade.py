# SPDX-License-Identifier: GPL-3.0-only
"""离线汇总、验证和两阶段命令行交接。枚举和工作进程均由本地假对象代替。"""
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_flash import signing
from test_pack_integrity import make_package
from usbtool import cli, edl_link, flashpack, health, worker


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(cli.detect, 'detect', lambda: pytest.fail('不能访问 USB'))
    monkeypatch.setattr(worker, 'start', lambda _: pytest.fail('不能启动真实工作进程'))


def test_summary_selects_labels_and_exports_once(local_dir, tmp_path, capsys):
    for label in ('X10', 'X2', 'B3'):
        folder = local_dir / 'health' / label
        folder.mkdir(parents=True)
        report = health.new_report(label, device={'serial': 'private-chip'})
        health.save_report(folder, dict(report, error='local-path-or-exception'))
    path = tmp_path / '体检.csv'
    args = ['health-summary', '--label', 'X2', '--label', 'X10', '--label', 'missing', '--csv', str(path)]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert '未完成 2' in out and 'missing' in out and 'B3' not in out
    assert 'private-chip' not in out and 'local-path-or-exception' not in out
    with path.open(encoding='utf-8-sig', newline='') as stream:
        assert [r['实物编号'] for r in csv.DictReader(stream)] == ['X2', 'X10']
    before = path.read_bytes()
    assert cli.main(args) == 1 and '已存在' in capsys.readouterr().err
    assert path.read_bytes() == before
    assert cli.main(['health-summary', '--label', '../bad']) == 1


def test_verify_takes_no_usb_or_cache(tmp_path, local_dir, signing, capsys):
    pack, manifest = make_package(tmp_path, signing)
    assert cli.main(['pack-verify', str(pack)]) == 0
    out = capsys.readouterr().out
    assert '校验通过' in out and 'UFI001C' in out
    for item in manifest['images'].values():
        assert f'{item["file"]}  {item["bytes"]} 字节' in out
    assert not local_dir.exists()
    pack.write_bytes(b'not a pack')
    assert cli.main(['pack-verify', str(pack)]) == 1 and '错误' in capsys.readouterr().err
    assert not local_dir.exists()


def _usb(port):
    return {'mode': 'usb', 'port': port}


def _enumeration(monkeypatch):
    # 首阶段与次阶段的总线地址可能不同。中间必须见到拔掉。
    values = iter([[_usb('1-2')], [_usb('1-2')], [], [_usb('1-7')]])
    monkeypatch.setattr(cli.detect, 'detect', lambda: (next(values), []))
    monkeypatch.setattr(cli.time, 'sleep', lambda _: None)


def _process(result, code=0, duplicate=False):
    event = worker.PREFIX + json.dumps({'type': 'result', 'action': 'flash', 'result': result})
    return SimpleNamespace(stdout=[event] * (2 if duplicate else 1), returncode=code, wait=lambda: code)


def _reply(job, retry_used=False):
    return {'phase': job['phase'], 'written': ['gpt'], 'skipped': [], 'done': job['phase'] == 'images',
            'manifest_sha256': job['expected_manifest_sha256'], 'device_fingerprint': 'a' * 64,
            'preparation_sha256': 'b' * 64, 'retry_used': retry_used}


def _args(pack):
    return ['flash', '--pack', str(pack), '--i-understand-this-erases-android', '--retry']


@pytest.mark.parametrize('used', (False, True))
def test_flash_pins_inputs_and_checks_handoff(monkeypatch, tmp_path, signing, capsys, used):
    pack, _ = make_package(tmp_path, signing)
    _enumeration(monkeypatch)
    jobs = []

    def start(job):
        worker.validate_job(job)
        jobs.append(job)
        return _process(_reply(job, used))

    monkeypatch.setattr(worker, 'start', start)
    assert cli.main(_args(pack)) == 0
    first, second = jobs
    assert first['phase'] == 'prepare' and first['port'] == '1-2' and first['retry'] is True
    assert second['phase'] == 'images' and second['port'] == '1-7' and second['retry'] is not used
    assert 'expected_fingerprint' not in first and 'expected_preparation_sha256' not in first
    assert second['expected_fingerprint'] == 'a' * 64 and second['expected_preparation_sha256'] == 'b' * 64
    for job in jobs:
        assert job['loader_sha256'] == edl_link.loader_digest(first['loader'])
        assert job['expected_manifest_sha256'] == flashpack.manifest_digest(first['pack_dir'])
    out = capsys.readouterr().out
    assert '已请求重启' in out and '待核实' in out and '正在重启' not in out


@pytest.mark.parametrize('fault', ['phase', 'manifest_sha256', 'device_fingerprint', 'preparation_sha256',
                                   'duplicate', 'nonzero', 'loader', 'manifest'])
def test_handoff_failure_never_starts_second_stage(monkeypatch, tmp_path, signing, capsys, fault):
    pack, _ = make_package(tmp_path, signing)
    _enumeration(monkeypatch)
    jobs = []

    def start(job):
        jobs.append(job)
        result = _reply(job)
        if fault == 'loader':
            Path(job['loader']).write_bytes(b'changed')
        elif fault == 'manifest':
            with (Path(job['pack_dir']) / 'manifest.json').open('ab') as stream:
                stream.write(b' ')
        elif fault in result:
            result[fault] = 'wrong'
        return _process(result, code=int(fault == 'nonzero'), duplicate=fault == 'duplicate')

    monkeypatch.setattr(worker, 'start', start)
    assert cli.main(_args(pack)) == 1
    assert len(jobs) == 1 and '已请求重启' not in capsys.readouterr().out


@pytest.mark.parametrize('sample', [([_usb('')], []), ([_usb('1-1'), _usb('1-2')], []),
                                    ([{'mode': 'serial', 'port': 'COM9'}], []), ([], ['libusb 枚举失败'])])
def test_bad_enumeration_never_selects_a_device(monkeypatch, sample):
    monkeypatch.setattr(cli.detect, 'detect', lambda: sample)
    with pytest.raises(ValueError):
        cli._wait_for_usb_device(False)


def test_timeout_does_not_open_usb():
    with pytest.raises(ValueError, match='本阶段未启动'):
        cli._wait_for_usb_device(True, timeout=0)
