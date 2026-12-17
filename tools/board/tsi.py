"""SophiaLake UART and SPI TSI loader. The parent enforces a hard wall deadline."""
import os
from contextlib import contextmanager
import time
import signal
import hashlib
import re
import sys
from pathlib import Path
from importlib.metadata import version


TIMEOUT_PHASES = {81: 'load', 82: 'execution', 83: 'DDR output'}


# A single loader process owns the phase timer for one arm.
active_phase = None


def arm_timer(code, seconds):
    global active_phase
    active_phase = code
    def expired(*_):
        print(TIMEOUT_PHASES[code] + ' timeout', file=sys.stderr, flush=True)
        raise SystemExit(code)
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)


SOC_REFUSAL = 'missing, changed or ambiguous SoC FTDI adapter'


def soc_product(node):
    try:
        product = (node / 'product').read_text().strip()
    except FileNotFoundError:
        raise ValueError(SOC_REFUSAL) from None
    if not product:
        raise ValueError(SOC_REFUSAL)
    return product.replace(' ', '_')


def unique_soc(usb):
    # The sealed OpenOCD configuration selects channel A by product alone.
    # Require exactly one matching parent, the one owning console channel B.
    def location(node):
        return ((node / 'busnum').read_text().strip(), (node / 'devnum').read_text().strip())

    matches = []
    for node in Path('/sys/bus/usb/devices').iterdir():
        if not re.fullmatch(r'[0-9]+-[0-9]+(?:\.[0-9]+)*', node.name):
            continue
        if ((node / 'idVendor').read_text().strip() == '0403'
                and (node / 'idProduct').read_text().strip() == '6010'
                and soc_product(node) == 'Dual_RS232-HS'):
            matches.append(location(node))
    if matches != [location(usb)]:
        raise ValueError(SOC_REFUSAL)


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
    # On Linux the ttyUSB device's parent is its USB interface. Read the
    # kernel attributes for the resolved tty, independently of the udev name.
    tty = Path('/sys/class/tty') / device.name
    interface = tty / 'device' / '..'
    usb = interface / '..'
    dev = device.stat().st_rdev
    expected = 'SophiaLake Bringup Platform' if fpga else 'Dual RS232-HS'
    actual = (usb / 'product').read_text().strip().replace(' ', '_') if fpga else soc_product(usb)
    if ((tty / 'dev').read_text().strip() != f'{os.major(dev)}:{os.minor(dev)}'
            or (interface / 'bInterfaceNumber').read_text().strip() != '01'
            or (usb / 'idVendor').read_text().strip() != '0403'
            or (usb / 'idProduct').read_text().strip() != '6010'
            or actual != expected.replace(' ', '_')):
        raise ValueError('USB identity mismatch for ' + name)
    try:
        serial = (usb / 'serial').read_text().strip()
    except FileNotFoundError:
        serial = ''
    identity = actual + ('_' + serial if serial else '')
    if not name.endswith('_' + identity + '-if01-port0') or os.readlink(name) != target:
        raise ValueError('stale USB link for ' + name)
    if fpga:
        timer = Path('/sys/bus/usb-serial/devices') / device.name / 'latency_timer'
        if timer.read_text().strip() != '1':
            raise ValueError('UART-TSI requires latency_timer = 1 ms on ' + str(device))
    else:
        unique_soc(usb)
    return str(device)


def estimate(rows):
    sizes = [length for _, _, _, length, _ in rows]
    if any(address % 4 or length % 4 for address, _, _, length, _ in rows):
        raise ValueError('unaligned TSI segment')
    chunks = sum((size + 1023)//1024 for size in sizes)
    # 20-byte header per 1 KiB request and two boot writes.
    write = sum(sizes) + 20*chunks + 52
    wire = write + sum(sizes) + 20*chunks
    return dict(baud=921600, chunk_bytes=1024, chunks=chunks, file_bytes=sum(row[2] for row in rows),
                memory_bytes=sum(sizes), wire_bytes=wire, write_seconds=round(write/90000, 3),
                estimated_seconds=round(wire/90000, 3))


def spi_estimate(rows, clock_hz=10000000, boot='entry_msip'):
    uart = estimate(rows)
    chunks, size = uart['chunks'], uart['memory_bytes']
    # Pinned SPITSI sends a 20-byte header and two trailer bytes on writes.
    # Reads clock 16 extra bytes for turnaround and the 0x88 start marker.
    write = size + 22*chunks + 26 + (30 if boot == 'entry_msip' else 0)
    total = write + size + 36*chunks
    return dict(clock_hz=clock_hz, write_wire_bytes=write, wire_bytes=total,
                write_seconds=round(write*8/clock_hz, 3), estimated_seconds=round(total*8/clock_hz, 3))


def program(tsi, raw, rows, boot):
    if boot not in ('entry_msip', 'msip_only'):
        raise ValueError('unknown boot sequence')
    for addr, offset, size, length, _ in rows:
        print(f'PT_LOAD {addr:#x} file={size} memory={length}', flush=True)
        for i in range(0, length, 1024):
            n = min(1024, length-i)
            chunk = raw[offset+i:offset+min(size,i+n)].ljust(n, b'\0')
            tsi.write_bytes(addr+i, chunk)
    # A later physical address may alias an earlier one on the board.
    for addr, offset, size, length, _ in rows:
        for i in range(0, length, 1024):
            n = min(1024, length-i)
            want = raw[offset+i:offset+min(size,i+n)].ljust(n, b'\0')
            if tsi.read_bytes(addr+i, n) != want:
                raise ValueError(f'TSI readback failed at {addr+i:#x}')
    if boot == 'entry_msip':
        tsi.write_longword(0x1000, 0x80000000)
    tsi.write_word(0x02000000, 1)


def output_seconds(m):
    return 10 + 2 * sum(r['bytes'] for r in m['outputs']) / 15000


def finish(tsi, m, arm, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        reply = tsi.read_bytes(m['tohost'], 8)
        if len(reply) != 8:
            raise TimeoutError('short tohost read')
        value = int.from_bytes(reply, 'little')
        if value:
            if value != 1:
                raise ValueError(f'bad tohost {value:#x}')
            budget = output_seconds(m)
            arm_timer(83, budget)
            deadline = time.monotonic() + budget
            print('tohost=1', flush=True)
            break
        time.sleep(.02)
    else:
        raise TimeoutError('execution timeout waiting for tohost')
    # __wrap_main publishes tohost before sweeping L1. Require two complete
    # consecutive matches against this arm under one non-renewable deadline.
    stable = 0
    while stable < 2:
        mismatch = None
        for row in m['outputs']:
            h = hashlib.sha256()
            for i in range(0, row['bytes'], 1024):
                n = min(1024, row['bytes']-i)
                data = tsi.read_bytes(row['address']+i, n)
                if len(data) != n:
                    raise TimeoutError('short DDR output read')
                h.update(data)
            print('DDR', row['id'], h.hexdigest(), flush=True)
            if h.hexdigest() != m['arms'][arm]['hashes'][row['id']]:
                mismatch = row['id']
        stable = stable + 1 if mismatch is None else 0
        if stable < 2:
            if time.monotonic() + .02 >= deadline:
                raise ValueError(f"{arm} DDR output {mismatch or 'unstable'} differs from qualified arm")
            time.sleep(.02)


@contextmanager
def uart_connection(name):
    from pyuartsi import UARTTSI
    if version('pyuartsi') != '2026.1.20':
        raise ValueError('wrong pyuartsi version')
    client = UARTTSI(port(name, True), 921600)
    serial = client.ser.ser
    try:
        serial.timeout = serial.write_timeout = 5
        yield client
    finally:
        serial.close()


def load(name, filename, expected, load_seconds, run_seconds, manifest_sha, link='uart_tsi'):
    from bench import path, digest, require
    from elftools.elf.elffile import ELFFile
    import io
    import json
    elf = path(filename)
    raw = elf.read_bytes()
    require(digest(raw) == expected, 'ELF changed')
    image = ELFFile(io.BytesIO(raw))
    rows = [[s[k] for k in ('p_paddr','p_offset','p_filesz','p_memsz','p_flags')]
            for s in image.iter_segments() if s['p_type'] == 'PT_LOAD']
    encoded = path(elf.parent/'manifest.json').read_bytes()
    require(digest(encoded) == manifest_sha, 'manifest changed')
    m = json.loads(encoded)
    require(image.header.e_entry == m['entry'] == 0x80000000 and rows == m['loads']
            and estimate(rows) == m['uart_tsi'], 'PT_LOAD mismatch')
    require(all(0 < float(t) <= 7200 for t in (load_seconds, run_seconds)), 'invalid loader deadline')
    arm_timer(81, float(load_seconds))
    cfg = json.loads(name)
    boot = cfg['boot']
    require(boot in ('entry_msip', 'msip_only'), 'unconfirmed boot sequence')
    if link == 'spi_tsi':
        import spi_link
        connection = spi_link.connect(cfg)
    else:
        require(link == 'uart_tsi', 'invalid TSI transport')
        connection = uart_connection(cfg['port'])
    print(link, elf.stem, boot, flush=True)
    started = time.monotonic()
    with connection as tsi:
        program(tsi, raw, rows, boot)
        if link == 'uart_tsi':
            tsi.ser.ser.flush()
        arm_timer(82, float(run_seconds))
        print('hart0 MSIP sent, verified load seconds', round(time.monotonic() - started, 3), flush=True)
        finish(tsi, m, elf.stem, float(run_seconds))
    signal.alarm(0)


def run_loader(args):
    try:
        load(*args)
    except OSError as exc:
        # PyFtdi wraps libusb timeouts as FtdiError, often before SIGALRM.
        if active_phase and (isinstance(exc, TimeoutError) or re.search('timed out|timeout', str(exc), re.I)):
            print(TIMEOUT_PHASES[active_phase] + ' timeout:', exc, file=sys.stderr, flush=True)
            raise SystemExit(active_phase) from exc
        raise


if __name__ == '__main__':
    sys.exit('STOP use ./bench with a confirmed board profile')
