# SPDX-License-Identifier: GPL-3.0-only
"""仅用公开的 235 版清单和签名测试，不生成签名，不需要私钥或设备。"""
import hashlib
import json
from pathlib import Path

import pytest

from usbtool import appverify


# 公共发布包的签名向量，不含应用二进制。CI 没有本地固件也能检查公钥、签名域和板型。
SIGNATURES = {
    'ufi001c': bytes.fromhex(
        'd7947c628cc9cba2623dae9436100d9439c6768c1558677de27a3e65646a07d2'
        'bd5811b27bc03b0db1791976407276afc9f81eb2fa15661e2d6ced43f0501802'),
    'ufi003-v02': bytes.fromhex(
        '7bbdde90ec0eb6460eedf316085f19f6df47c28843176a88547a7f1cfacf0c0a'
        'b80502f93fc1396d05b731e75177ff3445916b2b499e4ea5cec91a1a3bd16606'),
}
SOURCE = '32cc21ebcd39e192802dce0b4eddc594b8fec28a81e1f228fbd0ab1d28c54ce0'
FILES = (
    ('rustsimhub-core', 7013064, '9b0f92a9308ac2d42a1cc22e8f9d7507652729c0d14f2646e5a4eaad56d92261'),
    ('simhubctl', 893120, '76e89067a59f0c2d0b511ca4a6e9b967055854b51d65dedf0ead2849617f3db2'),
    ('rustsimhub-edge', 5468240, '1d51cd030e4ea596b126e3d4ef32d41a5c0ba6f70423d3a1f13e79c1cb9880e9'),
    ('rustsimhub-audio-alsa', 3934624, '5a4a9a920f3cc4b5d08abd772bdb27586598158ce7d059b6c6b7dc66329ae961'),
    ('rustsimhub-forwarder', 3359728, 'ab371eb3247bad8bb3225d92479ab41dc2aa807200c551dcec367a540294a299'),
    ('Opus-COPYING.txt', 1945, '01e1167d54a096d123cf6dfbbeb19587278845c6481d2d66d545669846079551'),
)


def manifest(board='ufi001c'):
    return {
        'format': 2, 'kind': 'application', 'board': board, 'arch': 'aarch64-linux',
        'epoch': 235, 'schema_min': 6, 'schema_max': 6, 'source_sha256': SOURCE,
        'development_fixtures': False,
        'files': [dict(name=name, bytes=size, sha256=digest) for name, size, digest in FILES],
    }


def encode(m):
    return json.dumps(m, separators=(',', ':')).encode()


def envelope(raw, signature):
    return b'RSHAPP01' + len(raw).to_bytes(4, 'big') + raw + signature


@pytest.mark.parametrize('board', SIGNATURES)
def test_public_header_and_exact_signed_bytes(board):
    raw, signature = encode(manifest(board)), SIGNATURES[board]
    header = envelope(raw, signature)
    with pytest.raises(ValueError, match='载荷截断'):
        appverify.verify_app(header, board)
    other = next(b for b in SIGNATURES if b != board)
    with pytest.raises(ValueError, match='平台'):
        appverify.verify_app(header, other)
    for altered in (envelope(raw + b' ', signature), envelope(raw, SIGNATURES[other]),
                    envelope(b'not json', signature), envelope(raw, bytes(64))):
        with pytest.raises(ValueError, match='签名无效'):
            appverify.verify_app(altered, board)


def test_valid_public_signature_does_not_authorize_same_length_garbage():
    header = envelope(encode(manifest()), SIGNATURES['ufi001c'])
    payload = bytes(sum(size for _, size, _ in FILES))
    with pytest.raises(ValueError, match='摘要不符.*rustsimhub-core'):
        appverify.verify_app(header + payload, 'ufi001c')


@pytest.mark.parametrize('data', [
    None, '', bytearray(), b'', b'RSHAPP01', b'RSHAPP00' + bytes(80),
    envelope(b'', bytes(64)), envelope(bytes(8193), bytes(64)), envelope(b'{}', bytes(63)),
    b'RSHAPP01\xff\xff\xff\xff' + bytes(64),
])
def test_invalid_header(data):
    with pytest.raises(ValueError, match='包头|长度'):
        appverify.verify_app(data, 'ufi001c')


def test_size_limits_before_signature():
    with pytest.raises(ValueError, match='总长度'):
        appverify.verify_app(b'RSHAPP01' + bytes(appverify.MAX_BUNDLE - 7), 'ufi001c')
    with pytest.raises(ValueError, match='载荷长度'):
        appverify.verify_app(envelope(b'{}', bytes(64)) + bytes(24 * 1024 * 1024 + 1), 'ufi001c')


@pytest.mark.parametrize('board', [None, [], 'ufi001', 'ufi003', 'UFI001C'])
def test_target_requires_exact_board(board):
    with pytest.raises(ValueError, match='目标板'):
        appverify.verify_app(envelope(encode(manifest()), SIGNATURES['ufi001c']), board)


@pytest.mark.parametrize('change', [
    {'format': 1}, {'format': 2.0}, {'epoch': 234}, {'epoch': 236}, {'epoch': 235.0},
    {'schema_min': 5}, {'schema_max': 7}, {'kind': 'system'}, {'arch': 'x86_64-linux'},
    {'source_sha256': SOURCE.upper()}, {'source_sha256': None}, {'unexpected': 0},
    {'development_fixtures': True}, {'development_fixtures': 0}, {'files': {}},
    {'files': [None] * 6}, {'files': []},
])
def test_manifest_profile(change):
    with pytest.raises(ValueError):
        appverify._manifest(encode(manifest() | change), 'ufi001c')


@pytest.mark.parametrize('change', [
    {'name': 'simhubctl'}, {'name': '../rustsimhub-core'}, {'bytes': True},
    {'bytes': 0}, {'bytes': -1}, {'bytes': 24 * 1024 * 1024}, {'sha256': '0' * 63},
    {'sha256': None}, {'unexpected': 1},
])
def test_file_fields_and_aggregate_limit(change):
    m = manifest()
    m['files'][0].update(change)
    with pytest.raises(ValueError):
        appverify._manifest(encode(m), 'ufi001c')


def test_malformed_manifest():
    raw = encode(manifest())
    for altered in (b'\xff', b'[]', b'{' + b'[' * 1500, b'[' * 2000 + b']' * 2000,
                    b'{"format":2,' + raw[1:], raw.replace(b'"bytes":1945', b'"bytes":1,"bytes":1945')):
        with pytest.raises(ValueError):
            appverify._manifest(altered, 'ufi001c')


def test_elf_checks_even_with_matching_digest():
    elf = bytearray(64)
    elf[:7] = b'\x7fELF\x02\x01\x01'
    elf[16], elf[18], elf[52] = 3, 183, 64

    def check(part):
        entry = dict(name='rustsimhub-core', bytes=len(part), sha256=hashlib.sha256(part).hexdigest())
        appverify._check_payloads([entry], memoryview(part))

    check(elf)
    elf[16] = 2
    check(elf)
    for i in (0, 4, 5, 6, 16, 18, 52):
        bad = elf.copy()
        bad[i] = 0
        with pytest.raises(ValueError, match='ARM64 ELF'):
            check(bad)
    with pytest.raises(ValueError, match='ARM64 ELF'):
        check(elf[:-1])


@pytest.mark.parametrize('board,length,digest', [
    ('ufi001c', 20671751, '02d97b701a7e8a16cbdffea25302e503647c75730cea8fc4925ad33c44af68b4'),
    ('ufi003-v02', 20671754, '6a24bbec9e8e7bc49a019e763923e2ad0de50755eb98a8661bda8047199a61d6'),
])
def test_local_public_release(board, length, digest):
    folder = Path(__file__).resolve().parents[1] / '.local' / 'dual-firmware-235' / 'app'
    path = folder / f'rustsimhub-{board}-235.rshapp'
    if not path.is_file():
        pytest.skip('完整公开固件未随源码分发')
    data = path.read_bytes()
    assert appverify.verify_app(data, board) == {
        'verified': True, 'board': board, 'arch': 'aarch64-linux', 'format': 2, 'epoch': 235,
        'schema_min': 6, 'schema_max': 6, 'source_sha256': SOURCE,
        'manifest_sha256': hashlib.sha256(encode(manifest(board))).hexdigest(),
        'sha256': digest, 'bytes': length,
    }
    with pytest.raises(ValueError, match='截断'):
        appverify.verify_app(data[:-1], board)
    with pytest.raises(ValueError, match='额外数据'):
        appverify.verify_app(data + b'\0', board)
    offset = len(envelope(encode(manifest(board)), SIGNATURES[board]))
    for name, size, _ in FILES:
        changed = bytearray(data)
        changed[offset] ^= 1
        with pytest.raises(ValueError, match=f'摘要不符.*{name}'):
            appverify.verify_app(bytes(changed), board)
        offset += size
