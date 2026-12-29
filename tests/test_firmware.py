# SPDX-License-Identifier: GPL-3.0-only
import hashlib
import zipfile
from pathlib import Path

import pytest

from usbtool import appverify, cli, edge, firmware as fw


@pytest.fixture
def kit(tmp_path, monkeypatch):
    path = tmp_path / 'both.rshbundle'
    files = {key: key.encode() for key in fw.ASSETS}
    with zipfile.ZipFile(path, 'w') as z:
        for key, data in files.items():
            z.writestr(key, data)
    monkeypatch.setattr(fw, 'BUNDLE_SHA', hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(fw, 'ASSETS', {k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
    seen = []

    def verify(raw, board):
        assert raw == files[fw.APP[board]]
        seen.append(board)
    monkeypatch.setattr(appverify, 'verify_app', verify)
    return path, seen


@pytest.mark.parametrize('pcb,board', fw.PCB.items())
def test_export_only_one(tmp_path, kit, pcb, board):
    path, seen = kit
    target = tmp_path / fw.APP[board]
    assert cli.main(['firmware', str(path), '--pcb', pcb, '--output-dir', str(tmp_path)]) == 0
    assert list(tmp_path.glob('*.rshapp')) == [target]
    assert target.read_bytes() == target.name.encode()
    assert seen == list(fw.BOARDS)
    target.write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        fw.export(path, board, tmp_path)
    assert target.read_bytes() == b'keep'


def test_reverify_on_export(tmp_path, kit):
    path, _ = kit
    fw.verify(path)
    path.write_bytes(path.read_bytes()[:-1] + b'x')
    with pytest.raises(ValueError):
        fw.export(path, 'ufi001c', tmp_path)
    assert not list(tmp_path.glob('*.rshapp'))


def test_fail_on_other_board_signature(tmp_path, kit, monkeypatch):
    path, _ = kit

    def verify(raw, board):
        if board == 'ufi003-v02':
            raise ValueError('bad signature')
    monkeypatch.setattr(appverify, 'verify_app', verify)
    with pytest.raises(ValueError, match='bad signature'):
        fw.export(path, 'ufi001c', tmp_path)
    assert not list(tmp_path.glob('*.rshapp'))


@pytest.mark.parametrize('invalid', ['ufi003', 'UFI001C_MB_V02', '', 'ufi001ct'])
def test_reject_unknown(invalid, tmp_path, kit):
    with pytest.raises(ValueError):
        fw.export(kit[0], invalid, tmp_path)


def test_wrong_mode(tmp_path, kit):
    path = kit[0].rename(tmp_path / 'wrong.rshpack')
    with pytest.raises(ValueError):
        fw.verify(path)
    assert cli.main(['firmware', str(path)]) == 1


@pytest.mark.parametrize('model,epoch', [
    ('UFI001C', 235), ('UFI003', 239), ('UFI001C_MB_V02', 234), ('UFI003_MB_V01', 230),
    ('UFI001C and UFI003', 121), ('UFI001CT', 234), ('unknown', 123), ('UFI003', True),
    ('UFI003', None), ('UFI003', 0), ('UFI003', '219'), (None, 219)
])
def test_unsupported_status(model, epoch):
    with pytest.raises(ValueError):
        fw.device_hint({'schema': 1, 'model': model, 'firmware_epoch': epoch})


@pytest.mark.parametrize('pcb,board', fw.PCB.items())
def test_read_never_writes(pcb, board):
    class Transport:
        def post(self, request, uncertain_on_failure):
            assert not uncertain_on_failure
            assert request == {'op': 'system_status', 'token': 'fixture'}
            return {'schema': 1, 'model': pcb, 'firmware_epoch': 232}
    session = object.__new__(edge.Session)
    session.token, session.transport = 'fixture', Transport()
    assert fw.device_hint(session.system_status()) == (board, 232)


def test_public_files(tmp_path):
    folder = Path(__file__).resolve().parents[1] / '.local/dual-firmware-235'
    if not (folder / fw.BUNDLE).is_file():
        pytest.skip('Download the public bundle for this integration test')
    assert '1.235' in fw.verify(folder / fw.BUNDLE)
    for board in fw.BOARDS:
        dest = fw.export(folder / fw.BUNDLE, board, tmp_path)
        assert hashlib.sha256(dest.read_bytes()).hexdigest() == fw.ASSETS[dest.name]


def test_open_firmware_disarms_prior_single_slot(monkeypatch):
    from unittest.mock import Mock
    from usbtool import gui_flash
    tab = object.__new__(gui_flash.FlashTab)
    tab.app = Mock()
    tab.app.busy.return_value = False
    tab.importing = False
    tab.manifest = {'kind': 'rustsimhub-flashpack'}
    tab.pack_dir = Path('old')
    tab.fingerprint = 'old'
    tab.stages = []
    for field in ('pack_label', 'pack_info', 'steps', 'state', 'import_button', 'kit_button',
                  'start_button', 'check_button'):
        setattr(tab, field, Mock())
    dialog = Mock()
    monkeypatch.setattr(gui_flash, 'FirmwareDialog', dialog)
    tab.open_firmware('dual.rshbundle')
    dialog.assert_called_once_with(tab.app, 'dual.rshbundle')
    assert tab.manifest is tab.fingerprint is tab.pack_dir is None
    tab.start_button.config.assert_called_once_with(state='disabled')
    tab.check_button.config.assert_called_once_with(state='disabled')
