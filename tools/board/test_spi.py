"""Offline SPI identity, protocol and transport guard regressions."""
from array import array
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


def usb_device():
    device = Mock(bus=1, address=7, port_numbers=(2, 3), product=ATTR['product'],
                  serial_number=CFG['serial'], iProduct=1, iSerialNumber=2)
    device.get_active_configuration.return_value = {(1, 0): Mock(bInterfaceNumber=1)}

    def descriptor(wValue, **kwargs):
        data = {0x300: b'\x09\x04', 0x301: device.product.encode('utf-16-le'),
                0x302: device.serial_number.encode('utf-16-le')}[wValue]
        return array('B', bytes([len(data)+2, 3]) + data)

    device.ctrl_transfer.side_effect = descriptor
    return device


class SPITests(unittest.TestCase):
    def setUp(self):
        self.attrs = dict(ATTR)
        self.usb = usb_device()
        for target, result in [('usb.core.find', [self.usb]), ('usb.util.dispose_resources', None),
                               ('pyftdi.spi.SpiController', Mock(frequency=10000000))]:
            mock = patch(target, return_value=result)
            self.addCleanup(mock.stop)
            self.controller = mock.start()
        self.controller.return_value.ftdi.get_latency_timer.return_value = 16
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
            with self.assertRaisesRegex(TimeoutError, 'TSI loader wall timeout'):
                bench.bounded_tsi([], .1, log, time.sleep)

    def test_descriptor_timeout(self):
        from usb.core import Device, USBTimeoutError

        class DeviceProbe:
            # Use PyUSB's actual properties, including its USBError handling.
            product, langids = Device.product, Device.langids
            _product = _langids = None
            bus, address, port_numbers, iProduct = 1, 7, (2, 3), 1
            ctrl_transfer = Mock(side_effect=USBTimeoutError('injected descriptor stall'))

        elf = Path('images/two_mlp/positive.elf')
        args = [json.dumps(CFG), elf, bench.digest(elf.read_bytes()), '10', '10',
                bench.digest(elf.with_name('manifest.json').read_bytes()), 'spi_tsi']
        old = signal.getsignal(signal.SIGALRM)
        try:
            with patch('usb.core.find', return_value=[DeviceProbe()]), self.assertRaises(SystemExit) as result:
                tsi.run_loader(args)
            self.assertEqual(result.exception.code, 81)
            self.controller.return_value.configure.assert_not_called()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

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
        for hz, latency in [(6000000, 16), (10000000, 1)]:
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
                tsi.program(client, b'AAAABBBB', [(0x80000000,0,4,8,7),(0x90000000,4,4,4,6)], 'entry_msip')
        ctrl.configure.assert_called_once_with(self.usb, interface=2, frequency=10000000, latency=16)
        ctrl.get_port.assert_called_once_with(cs=0, freq=10000000, mode=0)
        self.assertEqual(port.exchange.call_count, 3)
        ctrl.close.assert_called_once()

    def test_example_transport(self):
        profile = json.loads(Path(__file__).with_name('profile.example.json').read_bytes())
        image = {'transport': 'uart_tsi'}
        self.assertEqual(bench.transport(image, profile), 'spi_tsi')
        self.assertIs(profile['chip_ddr_test_passed'], False)
        for link in ('spi_tsi', 'uart_tsi'):
            self.assertIs(profile[link]['confirmed'], False)
        self.assertEqual(bench.transport(image, dict(profile, ddr_transport='uart_tsi')), 'uart_tsi')

    def test_transport(self):
        m = {'transport':'uart_tsi'}
        self.assertEqual(bench.transport(m, {'ddr_transport':'spi_tsi'}), 'spi_tsi')
        self.assertEqual(bench.transport({'transport':'jtag'}, {'ddr_transport':'spi_tsi'}), 'jtag')
        for bad in (None, 'jtag', 'spi'):
            with self.assertRaises(ValueError):
                bench.transport(m, {'ddr_transport':bad})


if __name__ == '__main__':
    unittest.main()
