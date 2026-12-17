"""No hardware. Exercise the exact live command path with real Spike UART over a PTY."""
import io
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
from unittest.mock import patch, Mock

import bench
from uart import UART


def reject(function, *args):
    try:
        function(*args)
    except (ValueError, TimeoutError, subprocess.TimeoutExpired) as error:
        print('REFUSED', error)
        return
    raise AssertionError('unexpected pass')


def main(name):
    root = bench.path(Path('images')/name)
    m = json.loads((root/'manifest.json').read_text())
    bench.validate(root, m)
    assert m['transport'] == 'uart_tsi' and m['name'] == name
    print('BRIDGE', name, flush=True)
    with tempfile.TemporaryDirectory(dir='tmp') as d:
        import threading
        import select
        import struct
        import tsi
        log = Path(d)
        master, slave = pty.openpty()
        wire, board = pty.openpty()
        console_name = '/dev/serial/by-id/usb-FTDI_Dual_RS232-HS-if01-port0'
        tsi_name = '/dev/serial/by-id/usb-FTDI_SophiaLake_Bringup_Platform_D537BD-if01-port0'
        for bad, fpga in [(console_name.replace('if01','if00'),False), (tsi_name,False),
                          (console_name,True), ('/dev/ttyUSB0',False), (tsi_name.replace('if01','if00'),True)]:
            reject(tsi.port, bad, fpga)
        profile = dict(package='A2', default_clock_hz=500000000, uart0=console_name,
                       chip_ddr_test_passed=True, config='TEST', serial_tl_hz=10000000,
                       bitstream_sha256='0'*64, ddr_base=0x80000000, usable_end=0xc0000000,
                       uart_tsi=dict(port=tsi_name, baud=921600, confirmed=True,
                                     load_seconds=2400, run_seconds=10))

        def read(n):
            data = b''
            while len(data) < n:
                assert select.select([wire], [], [], 5)[0], 'TSI idle'
                data += os.read(wire, n-len(data))
            return data

        def emulate(arm, passed):
            raw = (root/(arm+'.elf')).read_bytes()
            for addr, start, size, mem, _ in m['loads']:
                expected = raw[start:start+size]+bytes(mem-size)
                for i in range(0, mem, 1024):
                    part = expected[i:i+1024]
                    assert struct.unpack('<IQQ', read(20)) == (1, addr+i, len(part)//4-1)
                    assert read(len(part)) == part
            for addr, start, size, mem, _ in m['loads']:
                expected = raw[start:start+size]+bytes(mem-size)
                for i in range(0, mem, 1024):
                    part = expected[i:i+1024]
                    assert struct.unpack('<IQQ', read(20)) == (0, addr+i, len(part)//4-1)
                    os.write(wire, part)
            assert struct.unpack('<IQQQ',read(28)) == (1,0x1000,1,0x80000000)
            assert struct.unpack('<IQQI',read(24)) == (1,0x02000000,0,1)
            os.write(master, (root/(arm+'.uart')).read_bytes())
            for value in (0,1):
                assert struct.unpack('<IQQ', read(20)) == (0,m['tohost'],1)
                os.write(wire,struct.pack('<Q',value))
            for row in m['outputs']:
                expected = (root/f"{arm}-{row['index']}.bin").read_bytes()
                for i in range(0,len(expected),1024):
                    part = expected[i:i+1024]
                    assert struct.unpack('<IQQ',read(20)) == (0,row['address']+i,(len(part)+3)//4-1)
                    os.write(wire,part.ljust((len(part)+3)//4*4,b'\0'))
            passed.append(True)

        actual = bench.bounded
        def substitute_usb(argv, timeout, stream, pump):
            # Replace only udev lookup in the isolated process. Real pyserial, TSI and ELF parser.
            fixture = ('import sys,tsi; tsi.port=lambda name,fpga:sys.argv[1]; tsi.load(*sys.argv[2:])')
            env_path = str(Path(__file__).absolute().parent)
            with patch.dict(os.environ, PYTHONPATH=env_path+os.pathsep+os.environ.get('PYTHONPATH','')):
                actual([sys.executable,'-B','-c',fixture,os.ttyname(board), *argv[3:]],min(timeout,180),stream,pump)

        link = Mock()
        link.read_bytes.return_value = b'BAD!'
        reject(tsi.program, link, bytes(4), [(0x80000000, 0, 4, 4, 7)])
        link.write_word.assert_not_called()
        for bad in (b'', bytes(8), (3).to_bytes(8,'little')):
            link.read_bytes.return_value = bad
            reject(tsi.finish, link, m, 'positive', .01)
        def corrupt(a, n):
            if a == m['tohost']:
                return (1).to_bytes(8,'little')
            return bytes(n-1)+b'X'
        link.read_bytes.side_effect = corrupt
        try:
            reject(tsi.finish, link, m, 'positive', .1)
        finally:
            import signal
            signal.alarm(0)
        try:
            with patch('bench.port', side_effect=lambda name, fpga: os.ttyname(board if fpga else slave)), \
                 patch('bench.bounded', side_effect=substitute_usb):
                for arm in bench.ARMS:
                    passed = []
                    sender = threading.Thread(target=emulate, args=(arm,passed),daemon=True)
                    sender.start()
                    data = bench.live(root, m, arm, profile, log)
                    sender.join(5)
                    assert passed == [True]
                    print('PTY', arm, bench.parse(m, arm, data, True))
                reject(bench.live, root, m, 'positive', dict(profile, chip_ddr_test_passed=False), log)
                reject(bench.live, root, m, 'positive', dict(profile, usable_end=0x90000000), log)
            console = UART(os.ttyname(slave), 115200)
            try:
                reject(console.records, .05, io.BytesIO())
            finally:
                console.close()
        finally:
            for fd in [master,slave,wire,board]:
                os.close(fd)
        with (log/'timeout').open('wb') as stream:
            reject(bench.bounded, [sys.executable, '-c', 'import time; time.sleep(60)'], .1, stream)
            reject(bench.bounded, ['/usr/bin/false'], 1, stream)
        original = (root/'positive.uart').read_bytes()
        for bad in [original[:-1], original*2, original.replace(b'STATUS 0', b'STATUS 1'),
                    original.replace(b'DEVICE', b'FAKE'), original.replace(b'RETIRED ', b'RETIRED 0 '),
                    original.replace(b'LAUNCHES ', b'LAUNCHES 0 '), original.replace(b'HASH ', b'HASH x'),
                    (root/'negative.uart').read_bytes()]:
            reject(bench.parse, m, 'positive', bad)
        reject(bench.parse, m, 'negative', original)
        m['files']['positive.elf'] = '0'*64
        reject(bench.validate, root, m)
        print('PASS')


if __name__ == '__main__':
    for case in sys.argv[1:] or ['two_mlp']:
        main(case)
