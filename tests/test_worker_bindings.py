# SPDX-License-Identifier: GPL-3.0-only
"""任务绑定、只读预检与阶段交接。仅使用合成 GPT、临时签名和内存 Firehose 端点。"""
from pathlib import Path

import pytest

import test_flash as fx
from test_flash import scaled_layout, signing
from test_worker_detect import FakeLink, events
from test_write import FakeTarget
from usbtool import detect, edl_link, firehose_write, flashpack, oneclick, worker


@pytest.fixture
def job(tmp_path, signing, scaled_layout):
    loader = tmp_path / 'sample.mbn'
    loader.write_bytes(b'synthetic-loader')
    folder = flashpack.import_pack(fx.make_pack(tmp_path, signing, loader=loader, universal=True))
    manifest = flashpack.check_imported(folder)
    return {'action': 'preflight', 'pack_dir': str(folder), 'mode': 'usb', 'port': '3-4',
            'loader': str(folder / manifest['loader']['file']), 'allow_unknown_loader': True,
            'loader_sha256': manifest['loader']['sha256'],
            'expected_manifest_sha256': flashpack.manifest_digest(folder), 'reset_after': False}


class MemoryLink(FakeLink):
    def __init__(self, disk):
        super().__init__(disk)
        self.write_payload = None
        self.opens = 0

    def connect(self, loader, mode, port, log, write_payload=None):
        self.opens += 1
        assert self.opens == 1 and mode == 'usb' and port == '3-4'
        self.write_payload = write_payload
        return self

    def device_info(self):
        return dict(fx.DEVICE)

    def endpoints(self):
        assert self.write_payload is not None, '只读连接不应请求写入端点'
        target = FakeTarget(self.disk)
        target.out.write(firehose_write.configure_xml(self.write_payload))
        target.inp.read(4096)
        return target.out, target.inp


def execute(job, disk, capsys):
    link = MemoryLink(disk)
    worker.run(job, link_factory=link.connect)
    results = [e for e in events(capsys) if e['type'] == 'result']
    assert len(results) == 1 and results[0]['action'] == job['action']
    assert link.closed and link.opens == 1
    assert link.write_payload == job.get('chunk')
    assert link.resets == int(job.get('phase') == 'images')
    return results[0]['result']


def phase(job, name, **binding):
    return dict(job, action='flash', phase=name, chunk=dict(oneclick.PHASES)[name], confirmed=True, **binding)


def refuse_open(*args, **kwargs):
    pytest.fail('绑定校验失败的任务不应打开设备')


def test_preflight_has_no_write_no_reset_and_no_handoff(job, capsys, local_dir):
    disk = fx.StockDisk(tag=b'UFI001CT 20211106\0')
    original = bytes(disk.data)
    result = execute(job, disk, capsys)
    assert result['state'] == 'stock' and result['board']['family'] == 'UFI001C'
    assert result['arch'] == {'tz': 64, 'hyp': 64} and result['space']['enough']
    assert len(result['device_fingerprint']) == 64
    assert bytes(disk.data) == original
    assert all(not (local_dir / d).exists() for d in ('writes', 'flash', 'backups', 'write-attempts'))


@pytest.mark.parametrize('field,value', [
    ('port', ''), ('pack_dir', ''), ('mode', 'serial'), ('reset_after', True),
    ('expected_manifest_sha256', None), ('loader_sha256', 'a' * 63),
    ('expected_fingerprint', 'g' * 64), ('expected_preparation_sha256', None),
])
def test_invalid_or_missing_binding_refused_before_connect(job, field, value):
    task = phase(job, 'images', expected_fingerprint='a' * 64, expected_preparation_sha256='b' * 64)
    if value is None:
        task.pop(field)
    else:
        task[field] = value
    with pytest.raises(ValueError):
        worker.run(task, link_factory=refuse_open)


@pytest.mark.parametrize('change', ['reset_after', 'loader', 'forged_loader_digest', 'other_pack'])
@pytest.mark.parametrize('flash', [False, True])
def test_swapped_pack_and_same_size_loader_refused_before_connect(job, signing, tmp_path, change, flash):
    task = phase(job, 'prepare') if flash else job
    if change == 'reset_after':
        task['reset_after'] = True
    elif change == 'other_pack':
        other = fx.make_pack(tmp_path, signing, name='other.rshpack', loader=job['loader'])
        task['pack_dir'] = str(flashpack.import_pack(other))
        assert flashpack.manifest_digest(task['pack_dir']) != task['expected_manifest_sha256']
    else:
        path = Path(task['loader'])
        path.write_bytes(b'x' * path.stat().st_size)
        if change == 'forged_loader_digest':
            task['loader_sha256'] = edl_link.loader_digest(path)
    with pytest.raises(ValueError, match='重启|清单|加载器'):
        worker.run(task, link_factory=refuse_open)


def test_preflight_detects_same_size_image_damage_and_closes_without_reset(job):
    image = Path(job['pack_dir']) / 'boot.img'
    image.write_bytes(b'Z' * image.stat().st_size)
    disk = fx.StockDisk()
    before = bytes(disk.data)
    link = MemoryLink(disk)
    with pytest.raises(ValueError, match='完整性|清单'):
        worker.run(job, link_factory=link.connect)
    assert link.write_payload is None and not link.resets
    assert not link.opens or link.closed
    assert bytes(disk.data) == before


def test_no_real_open_if_port_reenumerated(job, monkeypatch):
    monkeypatch.setattr(detect, 'detect', lambda: ([{'mode': 'usb', 'port': '9-9'}], []))
    monkeypatch.setattr(edl_link, 'EdlLink', refuse_open)
    with pytest.raises(ValueError, match='端口'):
        worker.run(phase(job, 'prepare'))


def test_worker_preflight_prepare_images_are_bound_to_one_job(job, capsys):
    disk = fx.StockDisk()
    preflight = execute(job, disk, capsys)
    first = execute(phase(job, 'prepare', expected_fingerprint=preflight['device_fingerprint']), disk, capsys)
    assert first['written'] == ['gpt'] and not first['done']
    assert first['manifest_sha256'] == job['expected_manifest_sha256']
    assert first['device_fingerprint'] == preflight['device_fingerprint']
    active = oneclick.work_dir(job['pack_dir']) / 'active-device.json'
    assert active.is_file()
    task = phase(job, 'images', expected_fingerprint=first['device_fingerprint'],
                 expected_preparation_sha256=first['preparation_sha256'])
    before = bytes(disk.data)
    for field in ('expected_fingerprint', 'expected_preparation_sha256'):
        link = MemoryLink(disk)
        with pytest.raises(ValueError, match='指定的棒子|准备阶段记录'):
            worker.run({**task, field: '0' * 64}, link_factory=link.connect)
        assert link.closed and not link.resets and bytes(disk.data) == before
    final = execute(task, disk, capsys)
    assert final['done'] and final['written'] == list(flashpack.IMAGES)
    assert final['backup'] == first['backup'] and not active.exists()
