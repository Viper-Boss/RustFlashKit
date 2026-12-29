# SPDX-License-Identifier: GPL-3.0-only
"""Offline firmware distribution. No EDL calls or device installation here."""
import hashlib
import io
import json
import os
import re
from pathlib import Path
import tempfile
import zipfile

from . import flashpack

BOARDS = {'ufi001c': 'UFI001C', 'ufi003-v02': 'UFI003 V02'}
APP = {b: f'rustsimhub-{b}-235.rshapp' for b in BOARDS}
BUNDLE = 'RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle'
BASE = 'https://github.com/Viper-Boss/RustSimHub/releases/'
DOWNLOAD = BASE + 'download/firmware-kit-235/' + BUNDLE
INSTALL_PAGE = BASE + 'tag/ufi001c-ab-131-preview'
INSTALL_NAME = 'RustSimHub-UFI001C-4GB-AB-131-preview.rshpack'
INSTALL_SHA = 'fbfdf1aaaa87934bd1975d9d8a956ced592547a81147154579fa35c9eb7f89c5'
INSTALL_SIZE = 321658100
# Pinned independently of the archive. Only public assets from RustSimHub/v1.235.
ASSETS = {
    APP['ufi001c']: '02d97b701a7e8a16cbdffea25302e503647c75730cea8fc4925ad33c44af68b4',
    APP['ufi003-v02']: '6a24bbec9e8e7bc49a019e763923e2ad0de50755eb98a8661bda8047199a61d6',
    'compatibility-ufi001c.json': '2ede7100249146a843cd62918c635c66f47947c501247b8ab224a83ede7722fd',
    'compatibility-ufi003-v02.json': 'c3e60e83a405e327c564ae6fa03f932bfb58c130514d1535157c72ab2a6542e1',
    'RustSimHub-open-source-notices.tar.gz': 'e96b98e8072ffb7f615d2fef8379cd79db016db48784238fc9f8471cc085e39e',
    'rustsimhub-release.public': 'b4d95be3c5ec8d2ab862a92b9529729e29531218906b9065b289cf916e46369f',
}
BUNDLE_SHA = 'c8eaad66fba1e23ad6bb8c337c84c8126f7b07a1c82d1a2261dbdf62c7ed7335'


def _check(condition, text):
    if not condition:
        raise ValueError(text)


def _bundle(path):
    from .appverify import verify_app
    # Bound and authenticate the complete container before parsing any ZIP metadata.
    with open(path, 'rb') as f:
        raw = f.read(44 * 1024 * 1024)
    _check(len(raw) < 44 * 1024 * 1024 and hashlib.sha256(raw).hexdigest() == BUNDLE_SHA,
           '双机型包摘要不符，请下载原版 1.235 文件。')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        _check(sorted(z.namelist()) == sorted(ASSETS), '双机型包清单不符')
        payloads = {}
        for name, expected in ASSETS.items():
            entry = z.getinfo(name)
            _check(entry.compress_type == zipfile.ZIP_STORED and entry.file_size <= 24 * 1024 * 1024,
                   '固件成员格式或大小异常')
            data = z.read(entry)
            _check(hashlib.sha256(data).hexdigest() == expected, '固件文件损坏')
            if name in APP.values():
                payloads[name] = data
    for board, filename in APP.items():
        verify_app(payloads[filename], board)
    return payloads


def verify_install(path):
    """Validate the published A/B preview without routing it to the single-slot writer."""
    with open(path, 'rb') as f:
        _check(f.seek(0, 2) == INSTALL_SIZE, '仅支持官方 UFI001C 4 GB 131 公开预览版。')
        f.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: f.read(2**20), b''):
            digest.update(block)
        _check(digest.hexdigest() == INSTALL_SHA, '初装包与 131 公开预览版不符。')
        f.seek(0)
        with zipfile.ZipFile(f) as z:
            raw = z.read('manifest.json')
            flashpack._verify_signature(raw, z.read('manifest.sig'))
            m = json.loads(raw)
            _check(m['kind'] == 'rustsimhub-ab-flashpack' and m['board'] == 'ufi001c'
                   and m['profile_gb'] == 4 and m['version'] == '131-ufi001c-preview'
                   and len(m['images']) == 9, '初装清单不符')
            for entry in m['images'].values():
                h = hashlib.sha256()
                _check(z.getinfo(entry['file']).file_size == entry['bytes'], '镜像大小不符')
                with z.open(entry['file']) as image:
                    for chunk in iter(lambda: image.read(2**20), b''):
                        h.update(chunk)
                _check(h.hexdigest() == entry['sha256'], '初装镜像损坏')
    return 'UFI001C 4 GB · A/B 131 预览版 · 9 项镜像通过。仅限配套初装工具，勿用于已有 A/B 系统。'


def verify(path):
    if Path(path).suffix.lower() == '.rshpack':
        return verify_install(path)
    _bundle(path)
    return 'RustSimHub 1.235 · UFI001C / UFI003 V02 · 两份签名和全部文件通过。仅供已有系统升级。'


def export(path, board, directory):
    """Only the requested public app is exported. Never overwrite a previous download."""
    _check(board in BOARDS, '请核对确切板型，UFI003 须为 V02。')
    payload = _bundle(path)[APP[board]]
    with tempfile.TemporaryDirectory(dir=directory, prefix='.firmware-') as tmp:
        staged = Path(tmp) / APP[board]
        staged.write_bytes(payload)
        _check(hashlib.sha256(staged.read_bytes()).hexdigest() == ASSETS[APP[board]], '落盘校验失败')
        dest = Path(directory) / APP[board]
        # Windows rename refuses existing files. Use link on POSIX for the same guarantee.
        if os.name == 'nt':
            staged.rename(dest)
        else:
            os.link(staged, dest)
    return dest


PCB = {'UFI001C_MB_V01': 'ufi001c', 'UFI003_MB_V02': 'ufi003-v02'}


def device_hint(status):
    """Only suggest a board family. A device tree cannot confirm a PCB revision."""
    _check(isinstance(status, dict) and type(status.get('schema')) is int and status['schema'] == 1,
           '无法识别设备状态')
    model = status.get('model')
    _check(isinstance(model, str) and 0 < len(model) <= 120 and model.isprintable(), '设备未提供有效型号')
    matches = re.findall(r'(?<![A-Za-z0-9])UFI(?:003|001C)(?![A-Za-z0-9])', model.upper())
    _check(len(matches) == 1, '设备树型号无法确定，请核对系统信息及电路板丝印')
    revision = re.search(r'(?:^|[^A-Z0-9])V(\d+)(?:$|[^A-Z0-9])', model.upper())
    if revision:
        _check(revision.group(1) == ('01' if matches[0] == 'UFI001C' else '02'), '硬件版本不在支持范围')
    epoch = status.get('firmware_epoch')
    _check(type(epoch) is int and epoch > 0, '未报告已签名固件版本，请在设备上核对')
    _check(epoch < 235, '设备已安装 1.235 或更高版本，无需重复安装或降级')
    return ('ufi001c' if matches[0] == 'UFI001C' else 'ufi003-v02'), epoch
