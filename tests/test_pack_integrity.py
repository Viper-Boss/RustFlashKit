# SPDX-License-Identifier: GPL-3.0-only
"""离线合成固件包，覆盖导入、缓存修复和操作绑定。"""
import hashlib
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest

from test_flash import rewrite_zip, signing
from usbtool import flashpack


def make_package(tmp_path, signing, universal=True, with_loader=True, large=False):
    files = {}
    for index, name in enumerate(flashpack.IMAGES):
        path = tmp_path / f'{name}.img'
        n = flashpack.BLOCK + (flashpack.STREAM_BLOCK if large and name == 'rootfs' else 0)
        path.write_bytes(bytes([1 + index]) * n)
        files[name] = path
    loader = tmp_path / 'loader.mbn'
    loader.write_bytes(b'only a test fixture')
    pack = tmp_path / 'firmware.rshpack'
    manifest = flashpack.create_pack(pack, '本机测试', '1.0', files, signing, loader if with_loader else None, universal)
    return pack, manifest


@pytest.fixture
def package(tmp_path, signing):
    return make_package(tmp_path, signing)[0]


@pytest.mark.parametrize('universal,with_loader', [(False, False), (True, True)])
def test_verify_without_extracting(tmp_path, signing, local_dir, universal, with_loader):
    pack, manifest = make_package(tmp_path, signing, universal, with_loader, large=True)
    events = []
    assert flashpack.verify_pack(pack, lambda *args: events.append(args)) == manifest
    assert not local_dir.exists()
    total = sum(i['bytes'] for i in manifest['images'].values()) + manifest.get('loader', {}).get('bytes', 0)
    assert events[-1] == (total, total)
    assert all(event[1] == total for event in events)
    assert all(0 < after - before <= flashpack.STREAM_BLOCK
               for before, after in zip([0] + [e[0] for e in events], [e[0] for e in events]))


def test_binds_exact_raw_signed_manifest(package, signing):
    folder = flashpack.import_pack(package)
    with zipfile.ZipFile(package) as archive:
        raw = archive.read('manifest.json')
    digest = hashlib.sha256(raw).hexdigest()
    assert flashpack.manifest_digest(folder) == digest
    assert flashpack.check_imported(folder, deep=True, expected_digest=digest)
    assert not flashpack.check_imported(folder, expected_digest=digest[:16])
    # 同一组字段重新签名，操作绑定仍然必须失效。
    updated = raw + b'\n'
    (folder / 'manifest.json').write_bytes(updated)
    (folder / 'manifest.sig').write_bytes(flashpack.load_key(signing).sign(updated))
    assert flashpack.check_imported(folder, deep=True)
    assert not flashpack.check_imported(folder, deep=True, expected_digest=digest)
    with pytest.raises(flashpack.PackError, match='原目录已保留'):
        flashpack.import_pack(package)
    assert (folder / 'manifest.json').read_bytes() == updated


@pytest.mark.parametrize('name', ['rootfs.img', 'loader.mbn', 'manifest.sig'])
def test_repairs_same_length_corruption(package, name):
    folder = flashpack.import_pack(package)
    previous = (folder / name).read_bytes()
    (folder / name).write_bytes(bytes(len(previous)))
    assert not flashpack.check_imported(folder, deep=True)
    assert flashpack.import_pack(package) == folder
    assert (folder / name).read_bytes() == previous
    assert flashpack.check_imported(folder, deep=True)
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.parametrize('cached_damage', [False, True])
def test_bad_input_never_masked_by_cache(package, tmp_path, cached_damage):
    folder = flashpack.import_pack(package)
    if cached_damage:
        (folder / 'boot.img').write_bytes(b'save me')
    old = {p.name: p.read_bytes() for p in folder.iterdir()}
    bad = rewrite_zip(package, tmp_path / 'bad.rshpack',
                      lambda items: items.update({'boot.img': bytes(flashpack.BLOCK)}))
    for operation in (flashpack.verify_pack, flashpack.import_pack):
        with pytest.raises(flashpack.PackError, match='不一致'):
            operation(bad)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == old
    assert list(folder.parent.iterdir()) == [folder]


def test_interrupted_import_does_not_touch_other_jobs(package):
    other = flashpack.packs_dir() / 'another.partial'
    other.mkdir()
    (other / 'keep').write_bytes(b'other job')

    def stop(_done, _total):
        raise OSError('disk full')

    with pytest.raises(flashpack.PackError, match='disk full'):
        flashpack.import_pack(package, stop)
    assert list(flashpack.packs_dir().iterdir()) == [other]
    assert (other / 'keep').read_bytes() == b'other job'
    assert flashpack.import_pack(package).is_dir()


def test_free_space_preflight_only_for_new_copy(package, monkeypatch):
    with monkeypatch.context() as limited:
        limited.setattr(flashpack.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
        with pytest.raises(flashpack.PackError, match='磁盘空间不够'):
            flashpack.import_pack(package, lambda *_: pytest.fail('空间不足不应开始解包'))
        assert not list(flashpack.packs_dir().iterdir())
    folder = flashpack.import_pack(package)
    monkeypatch.setattr(flashpack.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    assert flashpack.import_pack(package) == folder
    (folder / 'boot.img').write_bytes(b'bad')
    with pytest.raises(flashpack.PackError, match='磁盘空间不够'):
        flashpack.import_pack(package)
    assert (folder / 'boot.img').read_bytes() == b'bad'


def test_failed_staged_copy_is_not_published(package, monkeypatch):
    original = flashpack._sha256

    def check(path):
        return '0' * 64 if path.name == 'rootfs.img' else original(path)

    monkeypatch.setattr(flashpack, '_sha256', check)
    with pytest.raises(flashpack.PackError, match='本地文件复核'):
        flashpack.import_pack(package)
    assert not list(flashpack.packs_dir().iterdir())


def test_publish_failure_rolls_back(package, monkeypatch):
    folder = flashpack.import_pack(package)
    (folder / 'boot.img').write_bytes(b'previous copy')
    rename = Path.rename

    def fail_publish(self, target):
        if self.name == 'ready' and target == folder:
            raise PermissionError('busy')
        return rename(self, target)

    monkeypatch.setattr(Path, 'rename', fail_publish)
    with pytest.raises(flashpack.PackError, match='busy'):
        flashpack.import_pack(package)
    assert (folder / 'boot.img').read_bytes() == b'previous copy'
    assert list(folder.parent.iterdir()) == [folder]


def test_non_package_file_never_deleted_on_repair(package):
    folder = flashpack.import_pack(package)
    (folder / 'boot.img').write_bytes(b'previous copy')
    (folder / 'mine.txt').write_text('preserve')
    with pytest.raises(flashpack.PackError, match='原目录已保留'):
        flashpack.import_pack(package)
    assert (folder / 'mine.txt').read_text() == 'preserve'
    assert (folder / 'boot.img').read_bytes() == b'previous copy'


def test_concurrent_import_refused_and_lock_released(package):
    folder = flashpack.import_pack(package)
    script = """
import sys
from usbtool import flashpack
flashpack.TRUSTED_KEYS = {sys.argv[1]: 'test'}
try:
    flashpack.import_pack(sys.argv[2])
except flashpack.PackError as error:
    if '锁定' not in str(error):
        raise
    sys.exit(23)
"""
    cmd = [sys.executable, '-c', script, next(iter(flashpack.TRUSTED_KEYS)), str(package)]
    with flashpack._import_lock(folder):
        assert subprocess.run(cmd, timeout=15).returncode == 23
    assert subprocess.run(cmd, timeout=15).returncode == 0
    assert flashpack.check_imported(folder, deep=True)


@pytest.mark.parametrize('name', ['../boot.img', r'..\boot.img', 'CON.img', 'com1.bin', 'LPT4.ext', 'nul', 'aux',
                                  'boot.img.', 'file:name', '.', '..', 'a\n', 'a\0', 'MANIFEST.JSON',
                                  'Manifest.Sig', 'ABOOT.img', 'Loader.MBN', True, 123, [], {}])
def test_ambiguous_windows_names_rejected(package, name):
    manifest = flashpack.verify_pack(package)
    manifest['images']['boot']['file'] = name
    with pytest.raises(flashpack.PackError):
        flashpack.validate_manifest(manifest)


@pytest.mark.parametrize('field,value', [('bytes', 0), ('bytes', True), ('bytes', '1'), ('bytes', -1),
                                         ('bytes', flashpack.LOADER_LIMIT + 1), ('sha256', 1),
                                         ('sha256', 'a' * 64 + '\n'), ('file', 'ROOTFS.img')])
def test_loader_validation(package, field, value):
    manifest = flashpack.verify_pack(package)
    manifest['loader'][field] = value
    with pytest.raises(flashpack.PackError):
        flashpack.validate_manifest(manifest)


@pytest.mark.parametrize('alter', [lambda raw: b'{"name":"duplicate",' + raw[1:],
                                   lambda _raw: b'{"bad":' + b'[' * 2000 + b']' * 2000 + b'}',
                                   lambda _raw: b'\xff', lambda raw: raw.replace(b'"file": "loader.mbn"', b'"file": 2')])
def test_invalid_signed_json(tmp_path, package, signing, alter):
    def edit(items):
        raw = items['manifest.json'] = alter(items['manifest.json'])
        items['manifest.sig'] = flashpack.load_key(signing).sign(raw)

    invalid = rewrite_zip(package, tmp_path / 'bad.rshpack', edit)
    with pytest.raises(flashpack.PackError):
        flashpack.verify_pack(invalid)


@pytest.mark.parametrize('issue,match', [('manifest.json', '清单'), ('manifest.sig', '签名'),
                                         ('deflated', '压缩'), ('link', '类型')])
def test_reject_before_reading_metadata(package, tmp_path, monkeypatch, issue, match):
    invalid = tmp_path / 'bad.rshpack'
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(invalid, 'w') as out:
        for name in src.namelist():
            info = zipfile.ZipInfo(name)
            value = src.read(name)
            if issue == name:
                value = bytes(flashpack.MANIFEST_LIMIT + 1 if name == 'manifest.json' else 65)
            if issue == 'deflated' and name == 'manifest.json':
                info.compress_type = zipfile.ZIP_DEFLATED
            if issue == 'link' and name == 'boot.img':
                info.external_attr = stat.S_IFLNK << 16
            out.writestr(info, value)
    monkeypatch.setattr(zipfile.ZipFile, 'read', lambda *a, **k: pytest.fail('不应读取元数据'))
    with pytest.raises(flashpack.PackError, match=match):
        flashpack.verify_pack(invalid)


def test_bad_zip_crc_reported_as_pack_error(package):
    raw = bytearray(package.read_bytes())
    raw[raw.index(b'\x02' * flashpack.BLOCK)] ^= 1
    package.write_bytes(raw)
    with pytest.raises(flashpack.PackError, match='CRC'):
        flashpack.import_pack(package)
    assert not list(flashpack.packs_dir().iterdir())


def test_directory_size_bound(tmp_path):
    path = tmp_path / 'oversized.rshpack'
    with zipfile.ZipFile(path, 'w') as archive:
        for i in range(65):
            info = zipfile.ZipInfo(f'{i}.img')
            info.comment = bytes(65535)
            archive.writestr(info, b'')
    with pytest.raises(flashpack.PackError, match='目录过大'):
        flashpack.verify_pack(path)


def test_bad_payload_length_rejected_before_streaming(package, tmp_path):
    altered = rewrite_zip(package, tmp_path / 'bad.rshpack', lambda items: items.update({'loader.mbn': b'short'}))
    with pytest.raises(flashpack.PackError, match='长度'):
        flashpack.import_pack(altered, lambda *_: pytest.fail('长度不符时不应处理镜像'))


def test_local_metadata_bounded_and_missing_folder(tmp_path):
    folder = tmp_path / 'missing'
    with pytest.raises(flashpack.PackError):
        flashpack.manifest_digest(folder)
    folder.mkdir()
    (folder / 'manifest.json').write_bytes(bytes(flashpack.MANIFEST_LIMIT + 1))
    with pytest.raises(flashpack.PackError):
        flashpack.manifest_digest(folder)
    assert flashpack.check_imported(folder) is None
