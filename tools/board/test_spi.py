"""Offline SPI identity, protocol and transport guard regressions."""
import json
import runpy
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bench
import tsi
import spi_link

CFG = dict(usb_path='1-2.3', serial='D537BD', interface=2, clock_hz=10000000,
           confirmed=True, load_seconds=2400, run_seconds=10, boot='entry_msip')
ATTR = dict(busnum='1', devnum='7', idVendor='0403', idProduct='6010',
            product='SophiaLake Bringup Platform', serial='D537BD', bInterfaceNumber='01')


class SPITests(unittest.TestCase):
    def setUp(self):
        self.attrs = dict(ATTR)
        self.usb = Mock(bus=1, address=7, port_numbers=(2, 3), product=ATTR['product'],
                        idVendor=0x403, idProduct=0x6010, serial_number=CFG['serial'])
        self.usb.get_active_configuration.return_value = {(1, 0): Mock(bInterfaceNumber=1)}
        for target, result in [('usb.core.find', [self.usb]), ('usb.util.dispose_resources', None),
                               ('pyftdi.spi.SpiController', Mock(frequency=10000000))]:
            mock = patch(target, return_value=result)
            self.addCleanup(mock.stop)
            self.controller = mock.start()
        self.controller.return_value.ftdi.get_latency_timer.return_value = 1
        original = Path.read_text
        def read(attr, *args, **kwargs):
            if not str(attr).startswith('/sys/bus/usb/'):
                return original(attr, *args, **kwargs)
            return self.attrs[attr.name] + '\n'
        reader = patch.object(Path, 'read_text', read)
        reader.start()
        self.addCleanup(reader.stop)

    def test_standalone_spi_refused(self):
        elf = Path('images/two_mlp/positive.elf')
        manifest = elf.with_name('manifest.json')
        for budget in ('0', '60'):
            argv = [tsi.__file__, json.dumps(CFG), str(elf), bench.digest(elf.read_bytes()),
                    budget, '10', bench.digest(manifest.read_bytes()), 'spi_tsi']
            with self.subTest(budget=budget), patch.object(sys, 'argv', argv), \
                    patch('spi_link.connect', side_effect=AssertionError('standalone reached SPI')) as connect:
                old = signal.getsignal(signal.SIGALRM)
                try:
                    with self.assertRaisesRegex(SystemExit, 'use ./bench'):
                        runpy.run_path(tsi.__file__, run_name='__main__')
                    connect.assert_not_called()
                finally:
                    signal.alarm(0)
                    signal.signal(signal.SIGALRM, old)

    def test_spi_parent_deadline(self):
        with tempfile.TemporaryFile(dir='tmp') as log, patch('bench.run_loader', lambda args: time.sleep(10)):
            with self.assertRaisesRegex(TimeoutError, 'SPI loader wall timeout'):
                bench.bounded_spi([], .1, log, time.sleep)

    def test_misdirected(self):
        for key, value in [('product', 'Dual RS232-HS'), ('serial', 'OTHER'), ('idProduct', '6011'),
                           ('bInterfaceNumber', '00'), ('busnum', '2'), ('devnum', '8')]:
            with self.subTest(key=key), patch.dict(self.attrs, {key:value}), self.assertRaises(ValueError):
                with spi_link.connect(CFG):
                    self.fail('misdirected link')
        for key, value in [('interface', 1), ('interface', 0), ('usb_path', 'ftdi:///1'),
                           ('usb_path', '1-2.4'), ('serial', ''), ('clock_hz', 0), ('confirmed', False)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                with spi_link.connect(dict(CFG, **{key:value})):
                    self.fail('bad profile')
        for key, value in [('product', 'Dual RS232-HS'), ('serial_number', 'STALE')]:
            with patch.object(self.usb, key, value), self.assertRaises(ValueError):
                with spi_link.connect(CFG):
                    self.fail('device changed')
        self.usb.get_active_configuration.return_value[(1, 0)].bInterfaceNumber = 0
        with self.assertRaises(ValueError):
            with spi_link.connect(CFG):
                self.fail('wrong interface')
        self.controller.return_value.configure.assert_not_called()

    def test_configuration_readback(self):
        ctrl = self.controller.return_value
        for hz, latency in [(6000000, 1), (10000000, 16)]:
            ctrl.frequency = hz
            ctrl.ftdi.get_latency_timer.return_value = latency
            with self.assertRaises(ValueError):
                with spi_link.connect(CFG):
                    self.fail('wrong SCK or latency')
        ctrl.get_port.assert_not_called()

    def test_alias(self):
        ctrl = self.controller.return_value
        port = ctrl.get_port.return_value
        ram = bytearray(8)
        def exchange(cmd, readlen=0):
            if readlen:
                return b'\x88' + ram + bytes(15)
            ram[:len(cmd)-22] = cmd[20:-2]
        port.exchange.side_effect = exchange
        with spi_link.connect(CFG) as client:
            with self.assertRaisesRegex(ValueError, 'readback failed at 0x80000000'):
                tsi.program(client, b'AAAABBBB', [(0x80000000,0,4,8,7),(0x90000000,4,4,4,6)])
        ctrl.configure.assert_called_once_with(self.usb, interface=2, frequency=10000000, latency=1)
        ctrl.get_port.assert_called_once_with(cs=0, freq=10000000, mode=0)
        self.assertEqual(port.exchange.call_count, 3)
        ctrl.close.assert_called_once()

    def test_transport(self):
        m = {'transport':'uart_tsi'}
        self.assertEqual(bench.transport(m, {'ddr_transport':'spi_tsi'}), 'spi_tsi')
        self.assertEqual(bench.transport({'transport':'jtag'}, {'ddr_transport':'spi_tsi'}), 'jtag')
        for bad in (None, 'jtag', 'spi'):
            with self.assertRaises(ValueError):
                bench.transport(m, {'ddr_transport':bad})


if __name__ == '__main__':
    unittest.main()
