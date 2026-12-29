# SPDX-License-Identifier: GPL-3.0-only
"""刷机包（.rshpack）：一个不压缩的 zip，含 manifest.json、manifest.sig 和镜像文件。

一键刷机会写启动链，所以刷机包必须有 Ed25519 签名，公钥写死在 TRUSTED_KEYS；没有“跳过校验”的选项。
镜像只能是 IMAGES 列出的这几种。包里还可以带 Firehose 加载器（高通专有文件，这样的包只能自用，不能公开分发）。
"""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import stat
import struct
import tempfile
import zipfile

from . import gpt_plan, paths

KIND = 'rustsimhub-flashpack'
IMAGES = ('aboot', 'boot', 'NSHSTATE', 'rootfs')  # 写入顺序
PARTITION_SECTORS = {'aboot': 2048, **{n: gpt_plan.NEW[n][1] for n in ('boot', 'NSHSTATE', 'rootfs')}}
BLOCK = 16384  # 镜像长度必须是它的整数倍：写入只发满块（见 firehose_write.chunk_size）
FILE_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
RESERVED = re.compile(r'(CON|PRN|AUX|NUL|COM\d|LPT\d)', re.IGNORECASE)
METADATA = {'manifest.json', 'manifest.sig'}
MANIFEST_LIMIT = 1 << 20
LOADER_LIMIT = 64 << 20
SIGNATURE_BYTES = 64  # Ed25519
STREAM_BLOCK = 4 << 20
BOARD_FAMILIES = {'ufi003': 'UFI003', 'ufi001c': 'UFI001C'}
UNIVERSAL_LAYOUT = 'preserve-nv-dynamic-v1'
UNIVERSAL_PROVISIONING = 'own-device-firstboot-v1'
# 刷机包签名公钥（私钥放在 RustSimHub/.private/flashpack-signing.key，不进 git）
TRUSTED_KEYS = {
    '9a4ea8cb4aa8715e2e90dc820d9c50da9fbca17fcb5300dbcd6cd201a1b4a858': 'RustSimHub 刷机包密钥 2026-11',
}


class PackError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise PackError(message)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(STREAM_BLOCK), b''):
            h.update(block)
    return h.hexdigest()


def generate_key(path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    with open(path, 'x', encoding='ascii') as stream:  # 绝不覆盖已有私钥
        stream.write(raw.hex())
    return public_key_hex(key)


def public_key_hex(key):
    from cryptography.hazmat.primitives import serialization
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def load_key(path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    with open(path, encoding='ascii') as stream:
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(stream.read().strip()))


def _file_name_ok(name):
    # 在所有平台按 Windows 语义校验，避免尾点、设备名、大小写别名覆盖目标。
    return (isinstance(name, str) and FILE_NAME.fullmatch(name) and not name.endswith('.')
            and not RESERVED.fullmatch(name.partition('.')[0]))


def _validate_file(name, info):
    _require(isinstance(info, dict) and set(info) == {'file', 'sha256', 'bytes'}, f'{name} 的清单项格式不对')
    _require(_file_name_ok(info['file']) and isinstance(info['sha256'], str)
             and HEX64.fullmatch(info['sha256']), f'{name} 的文件名或摘要无效')
    _require(type(info['bytes']) is int and info['bytes'] > 0, f'{name} 的长度无效')


def _files(manifest):
    return list(manifest['images'].values()) + ([manifest['loader']] if manifest.get('loader') else [])


def validate_manifest(manifest):
    _require(isinstance(manifest, dict) and type(manifest.get('format')) is int
             and manifest['format'] in (1, 2) and manifest.get('kind') == KIND, '不是受支持的刷机包')
    fields = {'format', 'kind', 'name', 'version', 'images', 'loader'}
    if manifest['format'] == 1:
        _require(set(manifest) <= fields | {'board'} and manifest.get('board') == 'ufi003', '刷机包不是给 UFI003 用的')
    else:
        _require(set(manifest) <= fields | {'boards', 'layout', 'provisioning'}, '刷机包清单含有未知字段')
        _require(manifest.get('boards') == list(BOARD_FAMILIES), '通用包必须声明 UFI003 与 UFI001C 两个板型')
        _require(manifest.get('layout') == UNIVERSAL_LAYOUT
                 and manifest.get('provisioning') == UNIVERSAL_PROVISIONING, '不支持的通用分区/首启适配方案')
    for field in ('name', 'version'):
        value = manifest.get(field)
        _require(isinstance(value, str) and value.strip() and value.isprintable(), '刷机包名称或版本无效')
    images = manifest.get('images')
    _require(isinstance(images, dict) and set(images) == set(IMAGES), f'刷机包必须正好包含 {", ".join(IMAGES)}')
    for name, info in images.items():
        _validate_file(name, info)
        size = info['bytes']
        _require(size % BLOCK == 0, f'{name} 的长度必须是 {BLOCK} 字节的整数倍')
        _require(size <= PARTITION_SECTORS[name] * 512, f'{name} 比目标分区大')
    loader = manifest.get('loader')
    if loader is not None:
        _validate_file('加载器', loader)
        _require(loader['bytes'] <= LOADER_LIMIT, '加载器过大')
    files = [i['file'].casefold() for i in _files(manifest)]
    _require(len(set(files)) == len(files) and not METADATA.intersection(files), '刷机包文件名重复或冲突')
    return manifest


def supported_families(manifest):
    return tuple(BOARD_FAMILIES[b] for b in manifest['boards']) if manifest['format'] == 2 else ('UFI003',)


def create_pack(output, name, version, images, key_path, loader=None, universal=False):
    """images: {'aboot': 路径, ...}。输出文件已存在时拒绝。"""
    key = load_key(key_path)
    manifest = {'format': 1, 'kind': KIND, 'name': name, 'version': version, 'board': 'ufi003', 'images': {}}
    if universal:
        manifest.pop('board')
        manifest.update(format=2, boards=list(BOARD_FAMILIES), layout=UNIVERSAL_LAYOUT,
                        provisioning=UNIVERSAL_PROVISIONING)
    entries = {}
    for image, path in images.items():
        manifest['images'][image] = {'file': f'{image}.img', 'sha256': _sha256(path), 'bytes': os.path.getsize(path)}
        entries[f'{image}.img'] = path
    if loader:
        manifest['loader'] = {'file': 'loader.mbn', 'sha256': _sha256(loader), 'bytes': os.path.getsize(loader)}
        entries['loader.mbn'] = loader
    validate_manifest(manifest)
    raw = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')
    _require(len(raw) <= MANIFEST_LIMIT, '刷机包清单过大')
    with zipfile.ZipFile(output, 'x', zipfile.ZIP_STORED, allowZip64=True) as pack:
        pack.writestr('manifest.json', raw)
        pack.writestr('manifest.sig', key.sign(raw))
        for arcname, path in entries.items():
            pack.write(path, arcname)
    return manifest


def _verify_signature(raw, signature, trusted=None):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    for public in (TRUSTED_KEYS if trusted is None else trusted):
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(signature, raw)
            return public
        except (InvalidSignature, ValueError):
            continue
    raise PackError('刷机包签名无效，或不是受信任的密钥签的，已拒绝')


def packs_dir():
    path = paths.local_dir() / 'packs'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, '刷机包清单含有重复字段')
        result[key] = value
    return result


def _signed_manifest(raw, signature):
    _require(0 < len(raw) <= MANIFEST_LIMIT, '刷机包清单为空或过大')
    _require(len(signature) == SIGNATURE_BYTES, '刷机包签名长度不对')
    _verify_signature(raw, signature)
    try:
        manifest = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_keys)
    except PackError:
        raise
    except (ValueError, RecursionError):
        raise PackError('刷机包清单不是有效 JSON') from None
    return validate_manifest(manifest)


class _ArchiveReader(io.BufferedReader):
    """ZipFile 构造时会按目录声明的大小整段读取，需在解析任何成员之前限制内存。"""
    def read(self, size=-1):
        _require(size <= STREAM_BLOCK, '刷机包 ZIP 目录过大')
        # Python 3.10 的 zipfile 在读取尾记录时会省略 size。
        data = super().read(STREAM_BLOCK + 1 if size < 0 else size)
        _require(len(data) <= STREAM_BLOCK, '刷机包 ZIP 目录过大')
        return data


def _inspect(pack):
    records = pack.infolist()
    names = {i.filename for i in records}
    _require(len(records) == len(names) and METADATA <= names, '刷机包有重名文件或缺少清单或签名')
    _require(len(names) in (len(IMAGES) + 2, len(IMAGES) + 3), '刷机包有清单之外的文件或缺少文件')
    for item in records:
        _require(item.compress_type == zipfile.ZIP_STORED and not item.flag_bits & 0x41
                 and item.file_size == item.compress_size, '刷机包不能压缩或加密')
        _require(_file_name_ok(item.filename) and item.orig_filename == item.filename
                 and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                 and not item.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT),
                 '刷机包文件名或文件类型无效')
    # 先检查元数据长度和算法，再读取内容。即使有合法缓存，也对这次选择的文件独立验签。
    _require(0 < pack.getinfo('manifest.json').file_size <= MANIFEST_LIMIT, '刷机包清单为空或过大')
    _require(pack.getinfo('manifest.sig').file_size == SIGNATURE_BYTES, '刷机包签名长度不对')
    raw, signature = pack.read('manifest.json'), pack.read('manifest.sig')
    manifest = _signed_manifest(raw, signature)
    files = _files(manifest)
    _require(names == METADATA | {f['file'] for f in files}, '刷机包里有清单之外的文件或缺少文件')
    for info in files:
        _require(pack.getinfo(info['file']).file_size == info['bytes'], f'{info["file"]} 长度与清单不一致')
    return manifest, raw, signature


@contextlib.contextmanager
def _open_pack(path):
    try:
        with _ArchiveReader(io.FileIO(os.fspath(path), 'rb')) as stream:
            # 预留一个流块给 ZIP 目录、文件头与注释。镜像总量不超过布局上限。
            capacity = sum(PARTITION_SECTORS.values()) * 512 + LOADER_LIMIT + MANIFEST_LIMIT
            _require(os.fstat(stream.fileno()).st_size <= capacity + STREAM_BLOCK, '刷机包过大')
            with zipfile.ZipFile(stream) as pack:
                yield pack, *_inspect(pack)
    except PackError:
        raise
    except (OSError, ValueError, EOFError, NotImplementedError, zipfile.BadZipFile, struct.error, OverflowError) as err:
        raise PackError(f'刷机包读取或导入失败：{err}') from None


def _stream_payloads(pack, manifest, progress, destination=None):
    files = _files(manifest)
    total, done = sum(i['bytes'] for i in files), 0
    for info in files:
        name = info['file']
        h = hashlib.sha256()
        count = 0
        output = (destination / name).open('xb') if destination is not None else contextlib.nullcontext()
        with output as sink, pack.open(name) as source:
            for block in iter(lambda: source.read(STREAM_BLOCK), b''):
                if sink is not None:
                    sink.write(block)
                h.update(block)
                count += len(block)
                done += len(block)
                if progress:
                    progress(done, total)
        _require(count == info['bytes'] and h.hexdigest() == info['sha256'],
                 f'{name} 与清单不一致，刷机包可能已损坏')


def verify_pack(path, progress=None):
    """只读验证所选文件的签名、内容和全部摘要，不创建任何目录或解包文件。"""
    with _open_pack(path) as (pack, manifest, _raw, _signature):
        _stream_payloads(pack, manifest, progress)
        return manifest


def _regular(path, directory=False):
    entry = path.lstat()
    if getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISDIR(entry.st_mode) if directory else stat.S_ISREG(entry.st_mode)


def _local_metadata(folder, name, limit):
    path = folder / name
    _require(_regular(folder, directory=True) and _regular(path) and 0 < path.stat().st_size <= limit,
             f'本地 {name} 的文件类型或大小无效')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    _require(0 < len(raw) <= limit, f'本地 {name} 为空或过大')
    return raw


def manifest_digest(folder):
    """已导入清单原始字节的完整 SHA256。摘要用来绑定操作，不能代替验签。"""
    try:
        return hashlib.sha256(_local_metadata(pathlib.Path(folder), 'manifest.json', MANIFEST_LIMIT)).hexdigest()
    except OSError as err:
        raise PackError(f'读取本地刷机包清单失败：{err}') from None


def check_imported(folder, deep=False, *, expected_digest=None):
    """同一份原始清单验签并核对绑定摘要。快速模式只查文件类型和长度，deep=True 另核对所有 SHA256。"""
    folder = pathlib.Path(folder)
    try:
        raw = _local_metadata(folder, 'manifest.json', MANIFEST_LIMIT)
        if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
            return None
        manifest = _signed_manifest(raw, _local_metadata(folder, 'manifest.sig', SIGNATURE_BYTES))
        for info in _files(manifest):
            path = folder / info['file']
            if not _regular(path) or path.stat().st_size != info['bytes'] or (deep and _sha256(path) != info['sha256']):
                return None
    except (OSError, ValueError):
        return None
    return manifest


@contextlib.contextmanager
def _import_lock(target):
    # 同一包不同进程不能同时发布。锁文件保留，锁本身随文件关闭或进程退出释放。
    with (target.parent.parent / f'.import-{target.name}.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as err:
            raise PackError(f'暂时无法锁定此刷机包，可能正在另一个窗口中导入：{err}') from None
        yield


def _publish(staged, target, manifest, raw):
    if not os.path.lexists(target):
        staged.rename(target)
        return
    # 只替换同一清单的损坏缓存。不得递归清理未知目录、其他包、链接或用户另外存放的文件。
    expected = METADATA | {f['file'] for f in _files(manifest)}
    _require(_local_metadata(target, 'manifest.json', MANIFEST_LIMIT) == raw
             and all(p.name in expected and _regular(p) for p in target.iterdir()),
             '已有目录与刷机包不符，原目录已保留，请检查本地缓存')
    # Windows 不能直接覆盖非空目录。旧目录单独留在临时工作区之外，以便发布失败时恢复。
    previous = staged.parent.with_suffix('.previous.partial')
    target.rename(previous)
    try:
        staged.rename(target)
    except BaseException:
        previous.rename(target)
        raise
    # 即便清理期间出现新文件，也不递归删除。清理失败时留下 .previous.partial，不用作刷机来源。
    with contextlib.suppress(OSError):
        for name in expected:
            (previous / name).unlink(missing_ok=True)
        previous.rmdir()


def import_pack(path, progress=None):
    """完整检查输入和本地缓存。首次导入或修复使用独立临时目录，全部通过后发布。"""
    with _open_pack(path) as (pack, manifest, raw, signature):
        digest = hashlib.sha256(raw).hexdigest()
        target = packs_dir() / digest[:16]
        with _import_lock(target):
            if check_imported(target, deep=True, expected_digest=digest) is not None:
                _stream_payloads(pack, manifest, progress)
                return target
            needed = sum(i['bytes'] for i in _files(manifest)) + len(raw) + len(signature)
            free = shutil.disk_usage(target.parent).free
            _require(free >= needed, f'导入磁盘空间不够，至少需要 {needed:,} 字节，本地剩余 {free:,} 字节')
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=f'{target.name}-', suffix='.partial') as temp:
                staged = pathlib.Path(temp) / 'ready'
                staged.mkdir()
                _stream_payloads(pack, manifest, progress, staged)
                (staged / 'manifest.json').write_bytes(raw)
                (staged / 'manifest.sig').write_bytes(signature)
                _require(check_imported(staged, deep=True, expected_digest=digest) is not None, '导入后的本地文件复核失败')
                _publish(staged, target, manifest, raw)
            return target
