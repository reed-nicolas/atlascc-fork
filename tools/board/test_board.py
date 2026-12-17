"""Focused offline regressions. No devices or board required."""
import hashlib
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import tsi


class TransportTests(unittest.TestCase):
    def test_usb_identity(self):
        for fpga, product, serial in [(False, 'Dual RS232-HS', ''), (True, 'SophiaLake Bringup Platform', 'D537BD')]:
            name = '/dev/serial/by-id/usb-FTDI_' + product.replace(' ', '_')
            name += ('_' + serial if serial else '') + '-if01-port0'
            attrs = dict(dev='188:7', bInterfaceNumber='01', product=product,
                         idVendor='0403', idProduct='6010', serial=serial)

            def read(path):
                if path.name == 'serial' and not serial:
                    raise FileNotFoundError()
                return attrs[path.name] + '\n'

            with patch('os.readlink', return_value='../../ttyUSB7'), patch.object(Path, 'is_symlink', return_value=False), \
                    patch.object(Path, 'stat', return_value=Mock(st_mode=0o020600, st_rdev=os.makedev(188, 7))), \
                    patch.object(Path, 'read_text', read):
                self.assertEqual(tsi.port(name, fpga), '/dev/ttyUSB7')
                for key, bad in [('bInterfaceNumber', '00'), ('product', 'Wrong product'),
                                 ('dev', '188:8'), ('idVendor', '1234'), ('idProduct', '1234'),
                                 ('serial', 'stale')]:
                    with self.subTest(fpga=fpga, key=key), patch.dict(attrs, {key: bad}):
                        if key != 'serial' or serial:
                            with self.assertRaises(ValueError):
                                tsi.port(name, fpga)
                with patch.object(Path, 'read_text', side_effect=FileNotFoundError):
                    with self.assertRaises(OSError):
                        tsi.port(name, fpga)

    def test_aliased_segments(self):
        link = Mock()
        ram = bytearray(8)
        def write(addr, data):
            ram[:len(data)] = data
        link.write_bytes.side_effect = write
        link.read_bytes.side_effect = lambda addr, n: ram[:n]
        rows = [(0x80000000, 0, 4, 8, 7), (0x90000000, 4, 4, 4, 6)]
        with self.assertRaisesRegex(ValueError, 'readback failed at 0x80000000'):
            tsi.program(link, b'AAAABBBB', rows)
        link.write_bytes.assert_any_call(0x80000000, b'AAAA' + bytes(4))
        link.write_longword.assert_not_called()
        link.write_word.assert_not_called()

    @patch('signal.setitimer')
    def test_wrong_output(self, timer):
        for arm in ('positive', 'negative'):
            m = dict(tohost=8, outputs=[dict(id='projection', address=16, bytes=4)],
                     arms={arm: dict(hashes={'projection': hashlib.sha256(b'PASS').hexdigest()})})
            link = Mock()
            link.read_bytes.side_effect = [(1).to_bytes(8, 'little'), b'FAIL']
            with self.assertRaisesRegex(ValueError, arm + '.*projection'):
                tsi.finish(link, m, arm, 1)


if __name__ == '__main__':
    unittest.main()
