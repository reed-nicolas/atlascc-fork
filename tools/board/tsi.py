"""SophiaLake UART-TSI loader. The parent enforces a hard wall deadline."""
import os
import re
import sys
from pathlib import Path
from importlib.metadata import version


def port(name, fpga):
    product = r'[\w.-]*SophiaLake_Bringup_Platform[\w.-]*' if fpga else r'FTDI_Dual_RS232-HS[\w.-]*'
    if (re.search(r'hammer|vlsi|tstech16[ci]|-if00', name, re.I)
            or not re.fullmatch('/dev/serial/by-id/usb-' + product + '-if01-port0', name)):
        raise ValueError('expected confirmed by-id if01 for ' + ('SophiaLake TSI' if fpga else 'chip UART0'))
    target = os.readlink(name)
    if not re.fullmatch(r'\.\./\.\./ttyUSB[0-9]+', target):
        raise ValueError('unexpected USB serial target')
    device = Path('/dev') / Path(target).name
    if device.is_symlink() or not device.is_char_device():
        raise ValueError('not a USB character device')
    return str(device)


def estimate(rows):
    sizes = [length for _, _, _, length, _ in rows]
    if any(address % 4 or length % 4 for address, _, _, length, _ in rows):
        raise ValueError('unaligned TSI segment')
    chunks = sum((size + 1023)//1024 for size in sizes)
    # 20-byte headers, first and last word readback per segment, two boot writes.
    wire = sum(sizes) + 20*chunks + 48*len(rows) + 52
    return dict(baud=921600, chunk_bytes=1024, chunks=chunks, file_bytes=sum(row[2] for row in rows),
                memory_bytes=sum(sizes), wire_bytes=wire, estimated_seconds=round(wire/90000, 3))


def program(tsi, raw, rows):
    for addr, offset, size, length, _ in rows:
        print(f'PT_LOAD {addr:#x} file={size} memory={length}', flush=True)
        for i in range(0, length, 1024):
            n = min(1024, length-i)
            chunk = raw[offset+i:offset+min(size,i+n)].ljust(n, b'\0')
            tsi.write_bytes(addr+i, chunk)
        for i in (0, length-4):
            want = raw[offset+i:offset+min(size,i+4)].ljust(4, b'\0')
            if tsi.read_bytes(addr+i, 4) != want:
                raise ValueError(f'TSI readback failed at {addr+i:#x}')
    tsi.write_longword(0x1000, 0x80000000)
    tsi.write_word(0x02000000, 1)


def load(name, filename, expected):
    from bench import path, digest, require
    from elftools.elf.elffile import ELFFile
    from pyuartsi import UARTTSI
    import io
    import json
    require(version('pyuartsi') == '2026.1.20', 'wrong pyuartsi version')
    elf = path(filename)
    raw = elf.read_bytes()
    require(digest(raw) == expected, 'ELF changed')
    image = ELFFile(io.BytesIO(raw))
    rows = [[s[k] for k in ('p_paddr','p_offset','p_filesz','p_memsz','p_flags')]
            for s in image.iter_segments() if s['p_type'] == 'PT_LOAD']
    m = json.loads(path(elf.parent/'manifest.json').read_bytes())
    require(image.header.e_entry == m['entry'] == 0x80000000 and rows == m['loads']
            and estimate(rows) == m['uart_tsi'], 'PT_LOAD mismatch')
    tsi = UARTTSI(port(name, True), 921600)
    serial = tsi.ser.ser
    try:
        serial.timeout = serial.write_timeout = 5
        program(tsi, raw, rows)
        serial.flush()
        print('hart0 MSIP sent', flush=True)
    finally:
        serial.close()


if __name__ == '__main__':
    load(*sys.argv[1:])
