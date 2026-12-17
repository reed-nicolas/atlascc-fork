"""No hardware. Exercise the exact live command path with real Spike UART over a PTY."""
import io
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
from unittest.mock import patch

import bench
from uart import UART


def reject(function, *args):
    try:
        function(*args)
    except (ValueError, TimeoutError, subprocess.TimeoutExpired) as error:
        print('REFUSED', error)
        return
    raise AssertionError('unexpected pass')


def main():
    root = Path('images/two_mlp').absolute()
    m = json.loads((root/'manifest.json').read_text())
    bench.validate(root, m)
    with tempfile.TemporaryDirectory(dir='tmp') as d:
        log = Path(d)
        master, slave = pty.openpty()
        device = os.ttyname(slave)
        adapter = log/'adapter'
        adapter.write_text('#!/usr/bin/env python3\n'
                           'import sys, pathlib, socket\n'
                           'elf = pathlib.Path(sys.argv[1])\n'
                           'assert int(sys.argv[2],0) == 0x80000000\n'
                           's = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)\n'
                           's.sendto(elf.with_suffix(".uart").read_bytes(),sys.argv[3])\n')
        adapter.chmod(0o700)
        import socket
        import threading
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.settimeout(5)
        endpoint = str(log/'console')
        sock.bind(endpoint)
        profile = dict(package='A2', default_clock_hz=500000000, uart0='/dev/ttyUSB9999',
                       chip_ddr_test_passed=True, spi_verified=True, config='TEST',
                       bitstream_sha256='0'*64, ddr_base=0x80000000, usable_end=0xc0000000,
                       spi=dict(executable=str(adapter.absolute()), sha256=bench.digest(adapter.read_bytes()),
                                load_seconds=4, run_seconds=4, args=['{elf}', '{entry}', endpoint]))
        try:
            with patch('uart.UART', side_effect=lambda name, baud: UART(device, baud)):
                for arm in bench.ARMS:
                    sender = threading.Thread(target=lambda: os.write(master, sock.recv(65536)))
                    sender.start()
                    data = bench.live(root, m, arm, profile, log)
                    sender.join(5)
                    print('PTY', arm, bench.parse(m, arm, data, True))
                reject(bench.live, root, m, 'positive', dict(profile, spi_verified=False), log)
            console = UART(device, 115200)
            try:
                reject(console.records, .05, io.BytesIO())
            finally:
                console.close()
        finally:
            sock.close()
            os.close(master)
            os.close(slave)
        with (log/'timeout').open('wb') as stream:
            reject(bench.bounded, [sys.executable, '-c', 'import time; time.sleep(60)'], .1, stream)
            reject(bench.bounded, ['/usr/bin/false'], 1, stream)
        original = (root/'positive.uart').read_bytes()
        for bad in [original[:-1], original*2, original.replace(b'STATUS 0', b'STATUS 1'),
                    original.replace(b'DEVICE', b'FAKE'), original.replace(b'RETIRED ', b'RETIRED 0 '),
                    original.replace(b'LAUNCHES 1', b'LAUNCHES 2'), original.replace(b'output ', b'output 1'),
                    (root/'negative.uart').read_bytes()]:
            reject(bench.parse, m, 'positive', bad)
        reject(bench.parse, m, 'negative', original)
        m['files']['positive.elf'] = '0'*64
        reject(bench.validate, root, m)
        print('PASS')


if __name__ == '__main__':
    main()
