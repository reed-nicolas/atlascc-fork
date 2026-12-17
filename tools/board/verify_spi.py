"""Run the live SPI loader and real PyFtdi codec against a simulated MPSSE and PTY."""
import json
import os
from pathlib import Path
import pty
import struct
from functools import partial
import sys
import tempfile
import time
from unittest.mock import patch

import bench
import tsi
from test_spi import CFG, usb_device


def exchanges(root, arm, m, console, boot, fault):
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
    for row in m['outputs'] * (100 if fault == 'corrupt' else 2):
        data = (root / f"{arm}-{row['index']}.bin").read_bytes()
        for i in range(0, len(data), 1024):
            yield 'DDR output', row['address']+i, data[i:i+1024]


def child(console, fault, args):
    from pyftdi.ftdi import Ftdi
    elf = bench.path(args[1])
    m = json.loads((elf.parent/'manifest.json').read_bytes())
    cfg = json.loads(args[0])
    assert args[-1] == 'spi_tsi'
    script = exchanges(elf.parent, elf.stem, m, console, cfg['boot'], fault)
    device = usb_device()
    totals = {'write': 0, 'verify': 0}

    class EmulatedFTDI(Ftdi):
        is_connected = False
        has_wide_port = True
        frequency_max = 30000000
        reply = None

        def open_mpsse_from_device(self, usb, interface, frequency, **kwargs):
            assert usb is device and interface == 2 and frequency == CFG['clock_hz']
            assert kwargs["latency"] == 16
            self.is_connected = True
            return frequency

        def get_latency_timer(self):
            return 16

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
            if fault in ('bad-opcode', 'bad-address') and phase == 'write':
                # Corrupt the first outgoing TSI header after PyFtdi has encoded it.
                data[9 if fault == 'bad-opcode' else 13] ^= 1
            frame, tail = data[9:9+n], data[9+n:]
            write = phase == 'write'
            header = struct.unpack('<IQQ', frame[:20])
            assert header == (int(write), address, (len(payload)-1)//4), 'outgoing TSI header mismatch'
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
        if fault == 'corrupt':
            tsi.output_seconds = lambda m: .1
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
                   chip_ddr_test_passed=name != 'two_mlp', config='TEST', bitstream_sha256='0'*64,
                   ddr_base=0x80000000, usable_end=0xc0000000, ddr_transport='spi_tsi',
                   spi_tsi=dict(CFG, boot=boot))
    master, slave = pty.openpty()
    try:
        with tempfile.TemporaryDirectory(dir='tmp') as d, patch('bench.port', return_value=os.ttyname(slave)), \
                patch('spi_link.identity'), patch('bench.run_loader', partial(child, master, fault)):
            for arm in bench.ARMS:
                log = Path(d)/(arm+'.loader')
                try:
                    data = bench.live(root, m, arm, profile, Path(d))
                except (TimeoutError, ValueError) as exc:
                    text = log.read_text()
                    if not fault:
                        print(text)
                        raise
                    if fault in ('bad-opcode', 'bad-address'):
                        assert 'outgoing TSI header mismatch' in text and 'hart0 MSIP sent' not in text, text
                    elif fault == 'missing-marker':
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
    if len(sys.argv) == 1:
        for fault in ('write', 'execution', 'DDR output', 'usb-timeout', 'bad-opcode', 'bad-address', 'corrupt', 'missing-marker'):
            run('two_mlp', fault)
        run('two_mlp', boot='msip_only')
    for name in sys.argv[1:] or ['two_mlp']:
        run(name)
    print('PASS')
