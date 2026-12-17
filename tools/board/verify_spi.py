"""Run the live SPI loader and real PyFtdi codec against a simulated MPSSE and PTY."""
import json
import os
from pathlib import Path
import pty
import struct
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

import bench
import tsi
from test_spi import CFG


def exchanges(root, arm, m, console, boot):
    raw = (root / (arm + '.elf')).read_bytes()
    for phase in ('write', 'verify'):
        for addr, start, size, length, _ in m['loads']:
            segment = raw[start:start+size].ljust(length, b'\0')
            for i in range(0, length, 1024):
                yield phase, addr+i, segment[i:i+1024]
    if boot == 'entry_msip':
        yield 'write', 0x1000, struct.pack('<Q', 0x80000000)
    yield 'write', 0x2000000, struct.pack('<I', 1)
    os.write(console, (root / (arm + '.uart')).read_bytes())
    for value in (0, 1):
        yield 'execution', m['tohost'], struct.pack('<Q', value)
    for row in m['outputs']:
        data = (root / f"{arm}-{row['index']}.bin").read_bytes()
        for i in range(0, len(data), 1024):
            yield 'DDR output', row['address']+i, data[i:i+1024]


def child(console, fault, args):
    from pyftdi.ftdi import Ftdi
    elf = bench.path(args[1])
    m = json.loads((elf.parent/'manifest.json').read_bytes())
    cfg = json.loads(args[0])
    assert args[-1] == 'spi_tsi'
    script = exchanges(elf.parent, elf.stem, m, console, cfg['boot'])
    device = Mock(bus=1, address=7, port_numbers=(2, 3), product='SophiaLake Bringup Platform',
                  serial_number=CFG['serial'])
    device.get_active_configuration.return_value = {(1, 0): Mock(bInterfaceNumber=1)}
    totals = {'write': 0, 'verify': 0}

    class EmulatedFTDI(Ftdi):
        is_connected = False
        has_wide_port = True
        frequency_max = 30000000
        reply = None

        def open_mpsse_from_device(self, usb, interface, frequency, **kwargs):
            assert usb is device and interface == 2 and frequency == CFG['clock_hz']
            assert kwargs["latency"] == 1
            self.is_connected = True
            return frequency

        def get_latency_timer(self):
            return 1

        def enable_adaptive_clock(self, enabled):
            assert not enabled

        def purge_buffers(self):
            assert self.reply is None

        def write_data(self, data):
            if data == b'\x87':  # initial controller flush
                return 1
            assert self.reply is None
            phase, address, payload = next(script)
            if fault == 'usb-timeout' and phase == 'verify':
                from pyftdi.ftdi import FtdiError
                raise FtdiError('UsbError: operation timed out')
            if fault == phase:
                time.sleep(10)
                raise AssertionError('missed phase deadline')
            # Mode 0, CS0 asserted, MSB first. Decode actual PyFtdi MPSSE packets.
            assert data[:7] == bytes.fromhex('80 0c 0b 80 04 0b 11'), data[:7].hex()
            n = int.from_bytes(data[7:9], 'little') + 1
            frame, tail = data[9:9+n], data[9+n:]
            write = phase == 'write'
            assert struct.unpack('<IQQ', frame[:20]) == (int(write), address, (len(payload)-1)//4)
            if write:
                assert frame[20:] == payload + b'\xff\xff'
                totals['write'] += n
            else:
                assert n == 20 and tail[0] == 0x24 and tail[3] == 0x87, (n,tail.hex())
                count = int.from_bytes(tail[1:3], 'little') + 1
                tail = tail[4:]
                assert count == (len(payload)+3)//4*4 + 16
                if phase == 'verify':
                    totals['verify'] += n + count
                if phase == 'DDR output' and fault == 'corrupt':
                    payload = bytes([payload[0] ^ 1]) + payload[1:]
                self.reply = (bytes(5) + b'\x88' + payload).ljust(count, b'\0')
                if fault == 'missing-marker':
                    self.reply = bytes(count)
            assert tail == bytes.fromhex('80 04 0b 80 0c 0b 80 08 0b'), tail.hex()
            return len(data)

        def read_data_bytes(self, count, attempts):
            data, self.reply = self.reply, None
            assert len(data) == count
            return data

        def close(self, freeze=False):
            self.is_connected = False

    timer = tsi.arm_timer
    def deadline(code, seconds):
        target = {81:'write', 82:'execution', 83:'DDR output'}[code]
        timer(code, .25 if fault == target else seconds)

    with patch('spi_link.identity', return_value=(1, 7, (2, 3))), \
         patch('usb.core.find', return_value=[device]), patch('usb.util.dispose_resources'), \
         patch('pyftdi.spi.Ftdi', EmulatedFTDI), patch('tsi.arm_timer', deadline):
        tsi.run_loader(args)
    assert next(script, None) is None
    estimate = tsi.spi_estimate(m['loads'], cfg['clock_hz'], cfg['boot'])
    assert totals['write'] == estimate['write_wire_bytes'] and sum(totals.values()) == estimate['wire_bytes']
    print('MPSSE verified', totals)


def run(name, fault='', boot='entry_msip'):
    root = bench.path(Path('images') / name)
    m = json.loads((root/'manifest.json').read_bytes())
    bench.validate(root, m)
    profile = dict(package='A2', default_clock_hz=100000000, uart0='mock', serial_tl_hz=10000000,
                   chip_ddr_test_passed=True, config='TEST', bitstream_sha256='0'*64,
                   ddr_base=0x80000000, usable_end=0xc0000000, ddr_transport='spi_tsi',
                   spi_tsi=dict(CFG, boot=boot))
    master, slave = pty.openpty()
    bounded, popen = bench.bounded, subprocess.Popen

    def launch(argv, timeout, stream, pump):
        assert argv[2].name == 'tsi.py' and argv[-1] == 'spi_tsi'
        cmd = [sys.executable, '-B', __file__, '--emulate', str(master), fault, *argv[3:]]
        with patch('subprocess.Popen', lambda *a, **kw: popen(*a, pass_fds=(master,), **kw)):
            bounded(cmd, min(timeout, 180), stream, pump)

    try:
        with tempfile.TemporaryDirectory(dir='tmp') as d, patch('bench.port', return_value=os.ttyname(slave)), \
                patch('spi_link.identity'), patch('bench.bounded', launch):
            for arm in bench.ARMS:
                log = Path(d)/(arm+'.loader')
                try:
                    data = bench.live(root, m, arm, profile, Path(d))
                except (TimeoutError, ValueError) as exc:
                    text = log.read_text()
                    if not fault:
                        print(text)
                        raise
                    if fault == 'missing-marker':
                        assert '0x88 marker' in text, text
                    elif fault == 'corrupt':
                        assert 'DDR output' in text and 'differs' in text, text
                    else:
                        expected = ('load' if fault in ('write', 'usb-timeout') else fault) + ' timeout'
                        assert expected in text and expected in str(exc), (text, exc)
                    print('REFUSED', fault, exc, flush=True)
                    return
                assert not fault and 'MPSSE verified' in log.read_text()
                print('SPI', name, arm, boot, bench.parse(m, arm, data, True), flush=True)
    finally:
        os.close(master)
        os.close(slave)


if __name__ == '__main__':
    if not __debug__:
        sys.exit('assertions required')
    if sys.argv[1:2] == ['--emulate']:
        child(int(sys.argv[2]), sys.argv[3], sys.argv[4:])
    else:
        if len(sys.argv) == 1:
            for fault in ('write', 'execution', 'DDR output', 'usb-timeout', 'corrupt', 'missing-marker'):
                run('two_mlp', fault)
            run('two_mlp', boot='msip_only')
        for name in sys.argv[1:] or ['two_mlp']:
            run(name)
        print('PASS')
