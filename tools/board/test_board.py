"""Focused offline regressions. No devices or board required."""
import hashlib
import runpy
import sys
import signal
import bench
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import tsi


class TransportTests(unittest.TestCase):
    def test_missing_soc_product(self):
        def read(p):
            if p.name == 'product' and p.parent.name == '1-4':
                raise FileNotFoundError(p)
            return dict(idVendor='0403', idProduct='6010', product='Dual RS232-HS',
                        busnum='1', devnum='3')[p.name]

        nodes = [Path('1-3'), Path('1-4')]
        with patch.object(Path, 'iterdir', return_value=nodes), patch.object(Path, 'read_text', read), \
                self.assertRaisesRegex(ValueError, 'ambiguous SoC FTDI adapter'):
            tsi.unique_soc(nodes[0])

    def test_standalone_uart(self):
        elf = Path('images/two_mlp/positive.elf')
        name = '/dev/serial/by-id/usb-FTDI_SophiaLake_Bringup_Platform_D537BD-if01-port0'
        attrs = dict(dev='188:7', bInterfaceNumber='01', product='SophiaLake Bringup Platform',
                     idVendor='0403', idProduct='6010', serial='D537BD', latency_timer='1')
        read = Path.read_text
        argv = [tsi.__file__, name, str(elf), bench.digest(elf.read_bytes()), '10', '10',
                bench.digest(elf.with_name('manifest.json').read_bytes()), 'uart_tsi']
        old = signal.getsignal(signal.SIGALRM)
        try:
            with patch.object(sys, 'argv', argv), patch('pyuartsi.UARTTSI',
                    side_effect=AssertionError('unguarded UART open')) as opened, \
                    patch('os.readlink', return_value='../../ttyUSB7'), \
                    patch.object(Path, 'is_symlink', return_value=False), \
                    patch.object(Path, 'stat', return_value=Mock(st_mode=0o020600, st_rdev=os.makedev(188, 7))), \
                    patch.object(Path, 'read_text', lambda p, **kw: attrs[p.name] if str(p).startswith('/sys/')
                                 else read(p, **kw)):
                with self.assertRaisesRegex(SystemExit, 'use ./bench'):
                    runpy.run_path(tsi.__file__, run_name='__main__')
                opened.assert_not_called()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

    def test_usb_identity(self):
        for fpga, product, serial in [(False, 'Dual RS232-HS', ''), (True, 'SophiaLake Bringup Platform', 'D537BD')]:
            name = '/dev/serial/by-id/usb-FTDI_' + product.replace(' ', '_')
            name += ('_' + serial if serial else '') + '-if01-port0'
            attrs = dict(busnum='1', devnum='4', latency_timer='1', dev='188:7', bInterfaceNumber='01', product=product,
                         idVendor='0403', idProduct='6010', serial=serial)

            def read(path):
                if path.name == 'serial' and not serial:
                    raise FileNotFoundError()
                return attrs[path.name] + '\n'

            with patch('os.readlink', return_value='../../ttyUSB7'), patch.object(Path, 'is_symlink', return_value=False), \
                    patch.object(Path, 'stat', return_value=Mock(st_mode=0o020600, st_rdev=os.makedev(188, 7))), \
                    patch.object(Path, 'read_text', read), patch.object(Path, 'iterdir', return_value=[Path('1-3')]):
                self.assertEqual(tsi.port(name, fpga), '/dev/ttyUSB7')
                with patch.dict(attrs, latency_timer='16'):
                    if fpga:
                        with self.assertRaisesRegex(ValueError, 'latency_timer'):
                            tsi.port(name, True)
                    else:
                        self.assertEqual(tsi.port(name, False), '/dev/ttyUSB7')
                for key, bad in [('bInterfaceNumber', '00'), ('product', 'Wrong product'),
                                 ('dev', '188:8'), ('idVendor', '1234'), ('idProduct', '1234'),
                                 ('serial', 'stale')]:
                    with self.subTest(fpga=fpga, key=key), patch.dict(attrs, {key: bad}):
                        if key != 'serial' or serial:
                            with self.assertRaises(ValueError):
                                tsi.port(name, fpga)
                with patch.object(Path, 'read_text', side_effect=FileNotFoundError):
                    with self.assertRaises(OSError if fpga else ValueError):
                        tsi.port(name, fpga)

    def test_ambiguous_soc(self):
        name = '/dev/serial/by-id/usb-FTDI_Dual_RS232-HS-if01-port0'
        attrs = dict(busnum='1', devnum='4', dev='188:7', bInterfaceNumber='01',
                     product='Dual RS232-HS', idVendor='0403', idProduct='6010', serial='')

        def read(p):
            return '5' if p.name == 'devnum' and p.parent.name == '1-4' else attrs[p.name]

        with patch('os.readlink', return_value='../../ttyUSB7'), patch.object(Path, 'is_symlink', return_value=False), \
                patch.object(Path, 'stat', return_value=Mock(st_mode=0o020600, st_rdev=os.makedev(188, 7))), \
                patch.object(Path, 'read_text', read):
            for nodes in (['1-3','1-4'], ['1-4'], []):
                with self.subTest(nodes=nodes), patch.object(Path, 'iterdir', return_value=list(map(Path,nodes))):
                    with self.assertRaisesRegex(ValueError, 'ambiguous'):
                        tsi.port(name, False)

    def test_aliased_segments(self):
        link = Mock()
        ram = bytearray(8)
        def write(addr, data):
            ram[:len(data)] = data
        link.write_bytes.side_effect = write
        link.read_bytes.side_effect = lambda addr, n: ram[:n]
        rows = [(0x80000000, 0, 4, 8, 7), (0x90000000, 4, 4, 4, 6)]
        with self.assertRaisesRegex(ValueError, 'readback failed at 0x80000000'):
            tsi.program(link, b'AAAABBBB', rows, 'entry_msip')
        link.write_bytes.assert_any_call(0x80000000, b'AAAA' + bytes(4))
        link.write_longword.assert_not_called()
        link.write_word.assert_not_called()

    @patch('signal.setitimer')
    def test_delayed_writeback(self, timer):
        m = dict(tohost=8, outputs=[dict(id='projection', address=16, bytes=4)],
                 arms={'positive':dict(hashes={'projection':hashlib.sha256(b'PASS').hexdigest()})})
        link = Mock()
        link.read_bytes.side_effect = [(1).to_bytes(8,'little'), b'OLD!', b'PASS', b'OLD!', b'PASS', b'PASS']
        tsi.finish(link, m, 'positive', 1)
        self.assertEqual(link.read_bytes.call_count, 6)
        timer.assert_called_once()

    @patch('signal.setitimer')
    @patch('tsi.output_seconds', return_value=.05)
    def test_wrong_output(self, budget, timer):
        for arm in ('positive', 'negative'):
            m = dict(tohost=8, outputs=[dict(id='projection', address=16, bytes=4)],
                     arms={arm: dict(hashes={'projection': hashlib.sha256(b'PASS').hexdigest()})})
            link = Mock()
            link.read_bytes.side_effect = lambda a, n: (1).to_bytes(8, 'little') if a == 8 else b'FAIL'
            with self.assertRaisesRegex(ValueError, arm + '.*projection'):
                tsi.finish(link, m, arm, 1)


if __name__ == '__main__':
    unittest.main()
