# SPDX-License-Identifier: GPL-3.0-only
"""离线核验双板固件所带的 RustSimHub 235 应用包。

封装和签名规则见 RustSimHub crates/update/src/{lib,bundle}.rs。这里只接受
本批次的版本、格式和数据库范围，校验结果不代表设备满足在线升级条件。
"""
import hashlib
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


# 公开发布的 rustsimhub-release.public。包内或同目录公钥均不得替换此信任根。
_RELEASE_KEY = bytes.fromhex('1547064f2f57cfe032c575f399446479f1b91007e50743b8dadfc2efbbabc862')
_DOMAIN = b'RustSimHub.AppManifest.v1\0'
_MAGIC = b'RSHAPP01'
_HEADER = len(_MAGIC) + 4
_SIGNATURE = 64
_MAX_MANIFEST = 8192
_MAX_PAYLOAD = 24 * 1024 * 1024
MAX_BUNDLE = _HEADER + _MAX_MANIFEST + _SIGNATURE + _MAX_PAYLOAD
_BOARDS = ('ufi001c', 'ufi003-v02')
_VERSION = {'format': 2, 'epoch': 235, 'schema_min': 6, 'schema_max': 6}
_FIELDS = {*_VERSION, 'kind', 'board', 'arch', 'source_sha256', 'development_fixtures', 'files'}
_FILES = (
    'rustsimhub-core', 'simhubctl', 'rustsimhub-edge', 'rustsimhub-audio-alsa',
    'rustsimhub-forwarder', 'Opus-COPYING.txt',
)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('应用清单包含重复字段')
    return result


def _manifest(raw: bytes, board: str) -> dict:
    try:
        m = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError('应用清单不是有效的 UTF-8 JSON') from exc
    if not isinstance(m, dict) or m.keys() != _FIELDS:
        raise ValueError('应用清单字段不完整或含未知字段')
    if any(type(m[k]) is not int or m[k] != v for k, v in _VERSION.items()):
        raise ValueError('应用版本不匹配，需要 235 版、格式 2、数据库版本 6')
    if m['kind'] != 'application' or m['development_fixtures'] is not False:
        raise ValueError('仅支持正式应用包')
    if m['board'] != board or m['arch'] != 'aarch64-linux':
        raise ValueError(f'应用平台不匹配，需要 {board} / aarch64-linux')
    source = m['source_sha256']
    if not isinstance(source, str) or not re.fullmatch(r'[0-9a-f]{64}', source):
        raise ValueError('应用源码摘要格式错误')
    files = m['files']
    if not isinstance(files, list) or len(files) != len(_FILES):
        raise ValueError('应用文件数量不匹配')
    total = 0
    for entry, name in zip(files, _FILES):
        if (not isinstance(entry, dict) or entry.keys() != {'name', 'bytes', 'sha256'}
                or entry['name'] != name):
            raise ValueError(f'应用文件清单错误，应为 {name}')
        size, digest = entry['bytes'], entry['sha256']
        if type(size) is not int or size <= 0 or total + size > _MAX_PAYLOAD:
            raise ValueError(f'应用文件长度超出范围，文件为 {name}')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError(f'应用文件摘要格式错误，文件为 {name}')
        total += size
    return m


def _check_payloads(files: list, payload: memoryview) -> None:
    if sum(e['bytes'] for e in files) != len(payload):
        raise ValueError('应用包载荷截断或带有额外数据')
    offset = 0
    for entry in files:
        name = entry['name']
        end = offset + entry['bytes']
        part = payload[offset:end]
        offset = end
        if hashlib.sha256(part).hexdigest() != entry['sha256']:
            raise ValueError(f'应用文件摘要不符，文件为 {name}')
        if name == 'Opus-COPYING.txt':
            continue
        if (len(part) < 64 or part[:7] != b'\x7fELF\x02\x01\x01'
                or int.from_bytes(part[16:18], 'little') not in (2, 3)
                or int.from_bytes(part[18:20], 'little') != 183
                or int.from_bytes(part[52:54], 'little') != 64):
            raise ValueError(f'{name} 不是有效的 ARM64 ELF 可执行文件')


def verify_app(data: bytes, board: str) -> dict:
    """核验公开应用包的签名、目标板与全部载荷。校验失败抛出 ValueError。"""
    if not isinstance(board, str) or board not in _BOARDS:
        raise ValueError('不支持的应用目标板')
    if (not isinstance(data, bytes) or not _HEADER <= len(data) <= MAX_BUNDLE
            or not data.startswith(_MAGIC)):
        raise ValueError('应用包头或总长度错误')
    size = int.from_bytes(data[len(_MAGIC):_HEADER], 'big')
    end = _HEADER + size
    start = end + _SIGNATURE
    if not 0 < size <= _MAX_MANIFEST or not 0 <= len(data) - start <= _MAX_PAYLOAD:
        raise ValueError('应用包清单、签名或载荷长度错误')
    raw = data[_HEADER:end]
    try:
        # 只验签清单原始字节，避免解析、重排 JSON 改变签名覆盖的内容。
        Ed25519PublicKey.from_public_bytes(_RELEASE_KEY).verify(data[end:start], _DOMAIN + raw)
    except InvalidSignature as exc:
        raise ValueError('应用包发布签名无效') from exc
    m = _manifest(raw, board)
    _check_payloads(m['files'], memoryview(data)[start:])
    return {
        'verified': True, 'board': m['board'], 'arch': m['arch'], **_VERSION,
        'source_sha256': m['source_sha256'], 'manifest_sha256': hashlib.sha256(raw).hexdigest(),
        'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
    }
