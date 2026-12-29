# SPDX-License-Identifier: GPL-3.0-only
import copy
import json
import subprocess
import sys

import pytest

from usbtool import device_lock, flashpack, gpt, gpt_plan, oneclick, writeplan
import test_flash as flash_tests
from test_flash import StockDisk, signing, make_pack, session, layout_of
from test_mbn import make_mbn


@pytest.fixture
def scaled_layout(monkeypatch):
    flash_tests.scaled_layout.__wrapped__(monkeypatch)


@pytest.mark.parametrize('tag', [b'UFI003_CT 20211210\0', b'UFI001CT 20211106\0'])
def test_one_signed_pack_flashes_both_boards(tmp_path, signing, scaled_layout, tag):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    disk = StockDisk(tag=tag)
    protected = {p['name']: disk.range(p['first_sector'], p['last_sector'])
                 for p in layout_of(disk)['partitions'] if p['name'] in gpt_plan.PROTECTED and p['name'] != 'aboot'}
    session(pack, 'prepare', disk)
    assert gpt_plan.classify(layout_of(disk), adaptive=True) == 'target'
    assert session(pack, 'images', disk)['done']
    for p in layout_of(disk)['partitions']:
        if p['name'] in protected:
            assert disk.range(p['first_sector'], p['last_sector']) == protected[p['name']]


def test_same_serial_different_nv_cannot_continue(tmp_path, signing, scaled_layout):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    first, second = StockDisk(seed=5), StockDisk(seed=7)
    a = session(pack, 'prepare', first)
    b = session(pack, 'prepare', second)
    assert a['device_fingerprint'] != b['device_fingerprint']
    assert a['backup'] != b['backup']
    before = bytes(first.data)
    with pytest.raises(oneclick.FlashStopped, match='设备身份'):
        session(pack, 'images', first)
    assert bytes(first.data) == before


def test_unstable_identity_refuses_before_writes(tmp_path, signing, scaled_layout):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    disk = StockDisk()
    part = next(p for p in layout_of(disk)['partitions'] if p['name'] == 'modemst1')
    disk.flaky = {part['first_sector']: {2}}
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='指纹不一致'):
        session(pack, 'prepare', disk)
    assert bytes(disk.data) == before


def test_requested_device_mismatch_refuses_before_writes(tmp_path, signing, scaled_layout):
    from usbtool import firehose_write
    from test_write import FakeTarget
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    disk = StockDisk()
    target = FakeTarget(disk)
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='指定的棒子'):
        oneclick.run_session(pack, 'prepare', disk.read, target.out, target.inp,
                             flash_tests.DEVICE, log=lambda m: None, expected_fingerprint='0'*64)
    assert bytes(disk.data) == before


@pytest.mark.parametrize('legacy_parts', [('tz',), ('hyp',), ('tz', 'hyp')])
def test_32bit_lower_firmware_blocks_before_any_write(tmp_path, signing, scaled_layout, legacy_parts):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    disk = StockDisk()
    for p in layout_of(disk)['partitions']:
        if p['name'] in legacy_parts or p['name'].removesuffix('bak') in legacy_parts:
            image = make_mbn(b'legacy').ljust(p['bytes'], b'\0')
            disk.data[p['first_sector']*512:(p['last_sector']+1)*512] = image
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='32位启动固件'):
        session(pack, 'prepare', disk)
    assert bytes(disk.data) == before
    assert not oneclick.paths.local_dir().joinpath('flash').exists()


def test_images_phase_rechecks_lower_firmware(tmp_path, signing, scaled_layout):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    disk = StockDisk()
    session(pack, 'prepare', disk)
    p = next(p for p in layout_of(disk)['partitions'] if p['name'] == 'hyp')
    disk.data[p['first_sector']*512:(p['last_sector']+1)*512] = make_mbn(b'old').ljust(p['bytes'], b'\0')
    before = bytes(disk.data)
    with pytest.raises(oneclick.FlashStopped, match='32位启动固件'):
        session(pack, 'images', disk)
    assert bytes(disk.data) == before


@pytest.mark.parametrize('field,value', [('boards', ['ufi003']), ('boards', ['ufi003', 'unknown']),
                                        ('layout', 'arbitrary'), ('provisioning', 'donor-nv')])
def test_universal_manifest_rejects_unknown_recipe(tmp_path, signing, scaled_layout, field, value):
    pack = flashpack.import_pack(make_pack(tmp_path, signing, universal=True))
    manifest = copy.deepcopy(flashpack.check_imported(pack))
    manifest[field] = value
    with pytest.raises(flashpack.PackError):
        flashpack.validate_manifest(manifest)


def real_stock(disk):
    names = gpt_plan.EXPECTED_STOCK
    ranges = [(131072,131072),(262144,1024),(263168,1024),(264192,2048),(266240,2048),
              (268288,1024),(269312,1024),(270336,1024),(271360,1024),(272384,1024),(273408,1024),
              (274432,2048),(276480,3072),(279552,3072),(282624,2048),(284672,2),(284674,16),
              (284690,20480),(393216,64),(393280,3072),(396352,32),(396384,32768),(429152,1638400),
              (2067552,65536),(2133088,262144),(2395232,32768),(2428000,disk-33-2428000)]
    return gpt.build_gpt(disk, [(n, first, first+count-1) for n,(first,count) in zip(names,ranges)], count=128)


@pytest.mark.parametrize('capacity', [7471104, 7634944, 7733248, 14942208])
def test_real_capacities_keep_all_protected_entries(capacity):
    primary, back = real_stock(capacity)
    new_primary, new_back, layout = gpt_plan.build(primary, back, adaptive=True)
    assert gpt_plan.classify(layout, adaptive=True) == 'target'
    old, new = writeplan.gpt_entries_by_name(primary), writeplan.gpt_entries_by_name(new_primary)
    assert all(old[name] == new[name] for name in gpt_plan.PROTECTED)
    parts = {p['name']: p for p in layout['partitions']}
    assert parts['rootfs']['bytes'] >= 1456963584
    assert parts['rootfs']['first_sector'] == 2134016
    assert parts['NSHSTATE']['index'] == 15
    assert parts['NSHSTATE']['sectors'] == 264159
    assert gpt.parse_gpt(new_primary, new_back, capacity)['gpt_sha256'] == layout['gpt_sha256']


def test_lock_rejects_another_process_and_releases():
    code = 'from usbtool.device_lock import exclusive\nwith exclusive(): print("acquired")'
    with device_lock.exclusive():
        busy = subprocess.run([sys.executable, '-c', code], capture_output=True)
        assert busy.returncode != 0
        assert b'RuntimeError' in busy.stderr
    free = subprocess.run([sys.executable, '-c', code], capture_output=True)
    assert free.returncode == 0 and b'acquired' in free.stdout


def test_write_timeout_does_not_claim_no_write(monkeypatch):
    from usbtool import worker
    events = []
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append(data['message']))
    def stopped(code):
        raise SystemExit(code)
    monkeypatch.setattr(worker.os, '_exit', stopped)
    dog = worker.Watchdog()
    dog.may_write = True
    try:
        with pytest.raises(SystemExit):
            dog.expire('read', 120)
        assert '未写入设备' not in events[0] and '可能不完整' in events[0]
    finally:
        dog.stop()
