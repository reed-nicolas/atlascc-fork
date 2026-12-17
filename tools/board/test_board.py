"""Focused offline regressions. No devices or board required."""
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

if __name__ == '__main__':
    unittest.main()
