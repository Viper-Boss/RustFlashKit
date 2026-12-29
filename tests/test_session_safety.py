# SPDX-License-Identifier: GPL-3.0-only
"""一键刷写两阶段的故障注入。所有数据、固件、签名和 USB 端点均为测试夹具。"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_flash as fx
from conftest import FakeDisk
from test_flash import StockDisk, layout_of, pack_dir, scaled_layout, session, signing
from test_write import FakeTarget
from usbtool import backup, firehose_write, flashpack, oneclick, write_runner


def execute(pack, phase, disk, **options):
    target = FakeTarget(disk)
    target.out.write(firehose_write.configure_xml(dict(oneclick.PHASES)[phase]))
    target.inp.read(4096)
    return oneclick.run_session(pack, phase, disk.read, target.out, target.inp,
                                fx.DEVICE, log=lambda _: None, **options)


def handoff(prepared):
    return {'expected_manifest_sha256': prepared['manifest_sha256'],
            'expected_preparation_sha256': prepared['preparation_sha256'],
            'expected_fingerprint': prepared['device_fingerprint']}


def part(disk, name):
    return next(p for p in layout_of(disk)['partitions'] if p['name'] == name)


def test_preflight_budget_and_projection_match_write(pack_dir):
    disk = StockDisk()
    manifest = flashpack.check_imported(pack_dir)
    layout, primary, secondary = backup.read_layout(disk.read)
    state, planned = oneclick.plan_layout(manifest, layout, primary, secondary)
    first = oneclick.space_budget(manifest, layout, state == 'stock')
    second = oneclick.space_budget(manifest)
    assert first['enough'] and first['required_bytes'] > second['required_bytes']
    assert second['required_bytes'] > oneclick.DISK_MARGIN + sum(i['bytes'] for i in manifest['images'].values())
    assert not oneclick.paths.backups_dir().exists()
    prepared = session(pack_dir, 'prepare', disk)
    assert state == 'stock' and planned == layout_of(disk)
    assert prepared['manifest_sha256'] == hashlib.sha256((pack_dir / 'manifest.json').read_bytes()).hexdigest()
    assert execute(pack_dir, 'images', disk, **handoff(prepared))['done']
    with pytest.raises(oneclick.FlashStopped, match='准备阶段'):
        execute(pack_dir, 'images', disk, **handoff(prepared))


@pytest.mark.parametrize('free_sequence', [(0,), (1 << 34, 0)])
def test_no_space_before_or_after_backup_never_changes_gpt(pack_dir, monkeypatch, free_sequence):
    disk = StockDisk()
    before = bytes(disk.data)
    frees = iter(free_sequence)
    monkeypatch.setattr(oneclick.shutil, 'disk_usage', lambda _path: SimpleNamespace(free=next(frees)))
    with pytest.raises(oneclick.FlashStopped, match='磁盘空间不够'):
        session(pack_dir, 'prepare', disk)
    assert bytes(disk.data) == before
    assert not (oneclick.work_dir(pack_dir) / 'active-device.json').exists()
    assert oneclick.paths.backups_dir().exists() == (len(free_sequence) == 2)


@pytest.mark.parametrize('change', [{'serial': None}, {'serial': '  '}, {'msm_id': None}])
def test_no_partial_device_identity(pack_dir, change):
    disk = StockDisk()
    with pytest.raises(oneclick.FlashStopped, match='序列号|MSM8916'):
        session(pack_dir, 'prepare', disk, device={**fx.DEVICE, **change})
    assert not disk.reads


def test_prepare_abort_invalidates_prior_handoff(pack_dir):
    disk = StockDisk()
    prepared = session(pack_dir, 'prepare', disk)
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='清单'):
        execute(pack_dir, 'prepare', disk, expected_manifest_sha256='0' * 64)
    with pytest.raises(oneclick.FlashStopped, match='准备阶段'):
        execute(pack_dir, 'images', disk, **handoff(prepared))
    assert bytes(disk.data) == before


def test_identical_device_and_pack_reprepared_is_a_different_job(pack_dir):
    disk = StockDisk()
    first = session(pack_dir, 'prepare', disk)
    old = Path(first['backup'])
    old_manifest = (old / backup.MANIFEST).read_bytes()
    second = session(pack_dir, 'prepare', disk)
    assert second['backup'] != first['backup']
    assert first['preparation_sha256'] != second['preparation_sha256']
    first_record = oneclick.work_dir(pack_dir, first['device_fingerprint']) / 'backup.json'
    assert json.loads(first_record.read_text(encoding='utf-8'))['folder'] == str(old)
    assert old_manifest == (old / backup.MANIFEST).read_bytes()
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='准备阶段记录已被替换'):
        execute(pack_dir, 'images', disk, **handoff(first))
    assert bytes(disk.data) == before
    assert execute(pack_dir, 'images', disk, **handoff(second))['done']


def test_new_preparation_ignores_wrong_cache_and_requires_fresh_dual_reads(pack_dir):
    first, second = StockDisk(), StockDisk(seed=11)
    first_result = session(pack_dir, 'prepare', first)
    other_result = session(pack_dir, 'prepare', second)
    stale = oneclick.work_dir(pack_dir, first_result['device_fingerprint']) / 'backup.json'
    stale.write_text(json.dumps({'folder': other_result['backup']}), encoding='utf-8')
    first.flaky = {part(first, 'fsg')['first_sector']: {2}}
    before = bytes(first.data)
    with pytest.raises(oneclick.FlashStopped, match='预检未通过'):
        session(pack_dir, 'prepare', first)
    assert bytes(first.data) == before


@pytest.mark.parametrize('target', ['manifest', 'image', 'receipt', 'folder'])
def test_missing_or_changed_backup_cannot_resume(pack_dir, target):
    disk = StockDisk()
    prepared = session(pack_dir, 'prepare', disk)
    folder = Path(prepared['backup'])
    if target == 'manifest':
        path = folder / backup.MANIFEST
        path.write_bytes(path.read_bytes() + b' ')
    elif target == 'image':
        image = folder / 'boot.img'
        image.write_bytes(b'X' * image.stat().st_size)
    elif target == 'folder':
        folder.rename(folder.with_name('not-this-job'))
    else:
        (folder / 'prepare.json').write_bytes(b'{}')
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='备份'):
        execute(pack_dir, 'images', disk, **handoff(prepared))
    assert bytes(disk.data) == before


def test_second_valid_signed_manifest_cannot_replace_confirmed_pack(pack_dir, tmp_path, signing):
    disk = StockDisk()
    prepared = session(pack_dir, 'prepare', disk)
    other = tmp_path / 'other.rshpack'
    flashpack.create_pack(other, 'Another', '2.0', fx.image_files(tmp_path), signing)
    folder = flashpack.import_pack(other)
    for name in ('manifest.json', 'manifest.sig'):
        (pack_dir / name).write_bytes((folder / name).read_bytes())
    assert flashpack.check_imported(pack_dir, deep=True)
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='清单'):
        execute(pack_dir, 'images', disk, **handoff(prepared))
    with pytest.raises(oneclick.FlashStopped, match='清单'):
        session(pack_dir, 'images', disk)
    assert bytes(disk.data) == before


@pytest.mark.parametrize('changed,match', [('gpt', '目标 GPT'), ('loader', '加载器'), ('tag', '板型标签'),
                                          ('modemst2', '保护区'), ('devinfo', '保护区')])
def test_replug_requires_same_layout_loader_board_and_protected_content(pack_dir, changed, match):
    disk = StockDisk()
    session(pack_dir, 'prepare', disk)
    device = dict(fx.DEVICE)
    if changed == 'gpt':
        disk.data[0] ^= 1  # 完全合法的布局，但保护 MBR 的字节已经变了。
    elif changed == 'loader':
        device['loader_sha256'] = 'e' * 64
    elif changed == 'tag':
        disk.set_tag(b'UFI003_CT 20221210\0')
    else:
        disk.data[part(disk, changed)['first_sector'] * 512] ^= 1
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match=match):
        session(pack_dir, 'images', disk, device=device)
    assert bytes(disk.data) == before


def test_instability_after_backup_refuses_before_gpt_program(pack_dir):
    disk = StockDisk()
    disk.flaky = {part(disk, 'fsg')['first_sector']: {3}}
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='保护区 fsg'):
        session(pack_dir, 'prepare', disk)
    assert bytes(disk.data) == before
    assert not list(write_runner.attempts_dir().glob('*.json'))


def test_skip_requires_three_consistent_reads(pack_dir):
    disk = StockDisk()
    session(pack_dir, 'prepare', disk)
    session(pack_dir, 'images', disk)
    session(pack_dir, 'prepare', disk)
    disk.flaky = {part(disk, 'aboot')['first_sector']: {3}}
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='目标区读取不一致'):
        session(pack_dir, 'images', disk)
    assert bytes(disk.data) == before


def test_interrupted_verification_persists_uncertain_status_and_attempt(pack_dir):
    disk = StockDisk()
    prepared = session(pack_dir, 'prepare', disk)

    def detach(label, _done, _total):
        if label.startswith('回读 '):
            raise OSError('synthetic disconnect')

    with pytest.raises(OSError, match='synthetic disconnect'):
        execute(pack_dir, 'images', disk, progress=detach, **handoff(prepared))
    reports = [json.loads(p.read_text(encoding='utf-8')) for p in
               (oneclick.paths.local_dir() / 'writes').glob('*/report.json')]
    failure = next(r for r in reports if r['step'] == 'aboot')
    assert failure['status'] == 'verification_failed' and failure['failed_phase'] == 'verifying'
    assert not failure['passed'] and Path(failure['attempt_marker']).is_file()
    assert execute(pack_dir, 'images', disk, **handoff(prepared))['skipped'] == ['aboot']


def test_explicit_retry_never_removes_prior_marker_before_payload_recheck(pack_dir):
    disk = StockDisk()
    prepared = session(pack_dir, 'prepare', disk)
    with pytest.raises(firehose_write.WriteFailed):
        session(pack_dir, 'images', disk, fault='nak_program')
    old = {p: p.read_bytes() for p in write_runner.attempts_dir().glob('*.json')}
    before = bytes(disk.data)

    def mutate(label, _done, _total):
        if label.startswith('前像 '):
            image = pack_dir / 'aboot.img'
            image.write_bytes(b'X' * image.stat().st_size)

    with pytest.raises(oneclick.FlashStopped, match='载荷已改变'):
        execute(pack_dir, 'images', disk, retry=True, progress=mutate, **handoff(prepared))
    assert {p: p.read_bytes() for p in write_runner.attempts_dir().glob('*.json')} == old
    assert bytes(disk.data) == before


@pytest.mark.parametrize('unsafe', ['../escape', '..\\escape', 'C:x', 'COM1', 'NUL.txt', 'bad:stream', 'x.'])
def test_untrusted_gpt_name_cannot_select_a_host_path(tmp_path, unsafe):
    disk = FakeDisk(parts=[(unsafe, 34, 66)])
    folder = backup.new_backup_dir(tmp_path / 'backups')
    with pytest.raises(backup.BackupError, match='分区名'):
        backup.run_backup(disk.read, folder, [unsafe])
    assert not list(folder.iterdir())


@pytest.mark.parametrize('field,value', [('file', '../boot.img'), ('first_sector', 0), ('sectors', 1),
                                         ('reread_sha256', '0' * 64), ('name', 'modem')])
def test_verify_rejects_misbound_items_even_with_valid_hash(disk, tmp_path, field, value):
    folder = backup.new_backup_dir(tmp_path / 'backups')
    manifest = backup.run_backup(disk.read, folder, ['boot'], log=lambda _: None)
    manifest['items'][0][field] = value
    backup.write_manifest(folder, manifest)
    assert backup.verify_backup(folder)[1]


@pytest.mark.parametrize('invalid', [[], None, {'layout': {}, 'items': [{}]}, {'layout': [], 'items': [None]}])
def test_malformed_backup_never_verified_or_used(disk, tmp_path, invalid):
    folder = backup.new_backup_dir(tmp_path / 'backups')
    backup.write_manifest(folder, invalid)
    manifest, errors = backup.verify_backup(folder)
    assert manifest is None and errors
