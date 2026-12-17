"""Fail closed on final Atlas RISC-V ELF bytes using the pinned compiler's decoders."""
import argparse
from pathlib import Path
import re
import struct
import subprocess

from atlas_mlir import deployment_link as link
from atlas_mlir.deploy import Refusal


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked(path):
    path = Path(path).absolute()
    require('..' not in path.parts and not re.search(r'hammer|vlsi|tstech16[ci]', str(path), re.I), 'restricted path')
    for parent in reversed([path, *path.parents]):
        require(not parent.is_symlink(), 'symlink in path')
    return path


def loads(raw):
    require(raw[:7] == b'\x7fELF\x02\x01\x01' and struct.unpack_from('<HH', raw, 16) == (2, 243),
            'expected executable RV64LE')
    entry, off = struct.unpack_from('<QQ', raw, 24)
    stride, count, secsize, sections = struct.unpack_from('<4H', raw, 54)
    require(stride == 56 and secsize == 64 and sections and count, 'missing ELF tables')
    result = []
    for i in range(count):
        kind, flags, start, va, pa, size, mem, _ = struct.unpack_from('<II6Q', raw, off + i * stride)
        if kind != 1:
            continue
        require(va == pa and size <= mem and start + size <= len(raw), 'invalid load')
        require(all(pa + mem <= addr or addr + length <= pa for addr, _, _, length, _ in result),
                'overlapping loads')
        result.append((pa, start, size, mem, flags))
    require(any(a == entry and f & 1 for a, _, _, _, f in result), 'no executable entry')
    return result


def offset(rows, address, size, execute=False):
    matches = [start + address - a for a, start, n, _, flags in rows
               if a <= address and address + size <= a+n and (not execute or flags & 1)]
    require(len(matches) == 1, 'missing file-backed load')
    return matches[0]


def check_interrupt_immediates(code):
    # 5f8095e checks register writes. Also catch CSRRWI/CSRRSI setting xIE.
    status = {0x300: ('mstatus', 8 | 2), 0x100: ('sstatus', 2), 0x200: ('vsstatus', 2)}
    for start, data in code:
        halves = dict(link._section_halfwords(start, data))
        pc = start
        while pc < start + len(data):
            length, word = link._instruction_at(halves, pc)  # already checked by _scalar_section_check
            if word & 0x707f in (0x5073, 0x6073) and word >> 20 in status:
                name, mask = status[word >> 20]
                require(not (word >> 15 & mask), f'{name} immediate enables interrupts at {pc:#x}')
            pc += length


def scan(path):
    path = checked(path)
    raw = path.read_bytes()
    rows = loads(raw)
    sections, symbols = link._elf_symbols(raw)
    entry = int.from_bytes(raw[24:32], 'little')
    code = []
    for _, kind, flags, addr, start, size, *_ in sections:
        if flags & 4 and size:
            require(kind == 1 and flags & 2 and start == offset(rows, addr, size, True), 'bad code mapping')
            code.append((addr, raw[start:start+size]))
    require(code, 'no executable sections')
    dis = subprocess.run(['riscv64-unknown-elf-objdump', '-d', str(path)], timeout=30,
                         check=True, capture_output=True, text=True).stdout
    link._core_errata_check(dis, code)
    link._scalar_section_check(code, entry=entry)
    check_interrupt_immediates(code)
    require(not re.search(r'\bcsr\w*\b.*(?:0x401|\b1025\b)', dis), 'unsupported CSR 0x401')
    images = []
    for name, (address, size, _) in symbols.items():
        if re.fullmatch('atlas_image_[a-f0-9]{64}', name):
            start = offset(rows, address, size)
            link._device_errata_check(raw[start:start+size])
            images.append(start)
    require(images, 'missing Atlas image symbols')
    return rows, offset(rows, entry, 32, True), images


def controls(path, scratch):
    # Alter a new copy each time, before any digest checks can mask the diagnostic.
    import tempfile
    _, start, images = scan(path)
    tests = [
        ('fence.i', 0x0050100f), ('PR 22', 0x42001057),
        ('issue 20', 0x00000453, 0x00002407), ('issue 20', 0x00000453, 0x2000),
        ('issue 20', 0x00000453, 0x2402),
        # vsetvli, scalar FP source, widening, masked divide/sqrt, reduction, convert and compare.
        ('OP-V', 0x0d0170d7), ('OP-V', 0x022550d7), ('OP-V', 0xc2209257),
        ('OP-V', 0x802190d7), ('OP-V', 0x4c2010d7), ('OP-V', 0x062190d7),
        ('OP-V', 0x4a2090d7), ('OP-V', 0x622190d7),
        # Shuttle PR 24, enable interrupts then divide/sqrt.
        ('mstatus immediate', 0x30046073, 0x183170d3), ('mstatus immediate', 0x30045073, 0x5a0170d3),
        # mstatus.SIE aliases sstatus.SIE (bit 1). Exercise both immediate forms.
        ('mstatus immediate', 0x30016073, 0x183170d3), ('mstatus immediate', 0x30016073, 0x580170d3),
        ('mstatus immediate', 0x30015073, 0x183170d3), ('mstatus immediate', 0x30015073, 0x580170d3),
        ('sstatus immediate', 0x10016073, 0x183170d3), ('vsstatus immediate', 0x20015073, 0x5a0170d3),
        ('mie write', 0x30409073, 0x183170d3), ('mie write', 0x30409073, 0x5a0170d3),
        ('vector load', 0x02000007), ('vector store', 0x02007027),
        ('mie write', 0x30409073), ('mie write', 0x3040a073),
        ('mie write', 0x3040d073), ('mie write', 0x3040e073),
        ('mstatus register', 0x30009073), ('sstatus register', 0x1000a073),
        ('vsstatus register', 0x20009073), ('startup', 0x00000013),
        ('0x401', 0x40102073), ('MXU FP8 pop', 0x0c000077), ('MXU FP8 pop', 0x0e001177),
    ]
    with tempfile.TemporaryDirectory(dir=checked(scratch)) as root:
        target = Path(root) / 'planted.elf'
        for expected, *words in tests:
            raw = bytearray(path.read_bytes())
            pos = images[0] if expected == 'MXU FP8 pop' else start + (0 if expected == 'startup' else 24)
            for word in words:
                struct.pack_into('<I', raw, pos, word)
                pos += 4
            target.write_bytes(raw)
            try:
                scan(target)
            except (Refusal, ValueError) as e:
                require(expected in str(e), f'unexpected refusal {e}')
                print('FLAG', *(f'{w:08x}' for w in words), e)
            else:
                raise ValueError(f'missed {expected}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('elf', nargs='+', type=Path)
    parser.add_argument('--plant', type=Path, help='scratch directory for control copies')
    args = parser.parse_args()
    for elf in args.elf:
        print('CLEAR', elf, len(scan(elf)[2]), 'images')
        if args.plant:
            controls(elf, args.plant)
