# SPDX-License-Identifier: GPL-3.0-only
"""Repack only the exact public RustSimHub v1.235 assets. No signing key needed."""
import hashlib
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from usbtool import firmware


def build(folder, output):
    with zipfile.ZipFile(output, 'x') as z:
        for name, digest in sorted(firmware.ASSETS.items()):
            data = (folder / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f'Original release file mismatch: {name}')
            info = zipfile.ZipInfo(name, (2026, 12, 27, 0, 0, 0))
            info.create_system = 0
            info.external_attr = 0x20
            z.writestr(info, data)
    print(firmware.verify(output))
    print(hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == '__main__':
    build(Path(sys.argv[1]), Path(sys.argv[2]))
