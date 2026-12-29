# SPDX-License-Identifier: GPL-3.0-only
"""核对高通 MBN（ELF32/ELF64）镜像自带的 SHA-256 哈希段。只读，纯计算。

哈希段是 p_flags 第 24–26 位为 2 的那个程序段：40 字节头之后，每个程序头一条 SHA-256，全零表示不校验。
移植自 RustSimHub 二手棒子离线分析用的校验办法（同一版权人）。
"""
import hashlib
import struct


def elf_info(data):
    """有界解析程序头，统一为 ELF32 字段顺序；不把 ELF 类别当作兼容性充分证明。"""
    if len(data) < 16 or data[:4] != b'\x7fELF' or data[4] not in (1, 2) or data[5] != 1:
        raise ValueError('不是受支持的小端 ELF32/ELF64')
    bits = 32 if data[4] == 1 else 64
    minimum, phsize = (52, 32) if bits == 32 else (64, 56)
    if len(data) < minimum:
        raise ValueError('ELF 头不完整')
    phoff, = struct.unpack_from('<I' if bits == 32 else '<Q', data, 28 if bits == 32 else 32)
    phentsize, phnum = struct.unpack_from('<HH', data, 42 if bits == 32 else 54)
    if phoff < minimum or phentsize != phsize or not 2 <= phnum <= 128 or phoff + phsize * phnum > len(data):
        raise ValueError('程序头无效')
    headers = []
    for i in range(phnum):
        if bits == 32:
            row = struct.unpack_from('<8I', data, phoff + phsize*i)
        else:
            kind, flags, off, va, pa, size, memory, align = struct.unpack_from('<II6Q', data, phoff + phsize*i)
            row = (kind, off, va, pa, size, memory, flags, align)
        if row[4] and row[1] + row[4] > len(data):
            raise ValueError('程序段超出镜像')
        headers.append(row)
    return {'bits': bits, 'headers': headers}


def verify(data):
    """返回 (通过的段数, 不通过的段号列表)。不是可校验的 MBN 时抛 ValueError。"""
    headers = elf_info(data)['headers']
    phnum = len(headers)
    hashed = [i for i, h in enumerate(headers) if (h[6] >> 24) & 7 == 2]
    if len(hashed) != 1:
        raise ValueError('没有唯一的哈希段')
    _, offset, _, _, size, _, _, _ = headers[hashed[0]]
    table = data[offset:offset + size]
    if len(table) < 40 + 32 * phnum:
        raise ValueError('哈希段不完整')
    passed, failed = 0, []
    for i, (_, seg_offset, _, _, seg_size, _, _, _) in enumerate(headers):
        if i == hashed[0]:
            continue
        want = table[40 + 32 * i:72 + 32 * i]
        if want == bytes(32):
            continue
        if seg_offset + seg_size <= len(data) and hashlib.sha256(data[seg_offset:seg_offset + seg_size]).digest() == want:
            passed += 1
        else:
            failed.append(i)
    return passed, failed


def intact(data):
    """所有带哈希的段都通过，且至少有一段。"""
    try:
        passed, failed = verify(data)
    except ValueError:
        return False
    return passed > 0 and not failed
