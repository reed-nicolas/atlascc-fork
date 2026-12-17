"""Open only the confirmed SophiaLake FPGA MPSSE interface on Linux."""
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
import re

import spi_pin


def identity(cfg):
    # Linux USB interface 01 is PyFtdi interface 2 (channel B).
    name = cfg['usb_path']
    hz = cfg['clock_hz']
    if (cfg['confirmed'] is not True or type(cfg['interface']) is not int or cfg['interface'] != 2
            or not re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*(?:\.[1-9][0-9]*)*', name)
            or not re.fullmatch(r'[A-Za-z0-9_.-]+', cfg['serial'])
            or type(hz) is not int or not 0 < hz <= 30000000
            or cfg['boot'] not in ('entry_msip', 'msip_only')):
        raise ValueError('unconfirmed FPGA SPI identity, channel, clock or boot')
    root = Path('/sys/bus/usb/devices')
    usb = root / name
    bus, ports = name.split('-')
    if ((usb / 'busnum').read_text().strip() != bus
            or (usb / 'idVendor').read_text().strip() != '0403'
            or (usb / 'idProduct').read_text().strip() != '6010'
            or (usb / 'product').read_text().strip().replace(' ', '_') != 'SophiaLake_Bringup_Platform'
            or (usb / 'serial').read_text().strip() != cfg['serial']
            or (root / (name + ':1.1') / 'bInterfaceNumber').read_text().strip() != '01'):
        raise ValueError('SPI requires SophiaLake FPGA FT2232H channel B')
    return int(bus), int((usb / 'devnum').read_text()), tuple(map(int, ports.split('.')))


@contextmanager
def connect(cfg):
    location = identity(cfg)
    if version('pyftdi') != '0.56.0' or version('pyusb') != '1.3.1':
        raise ValueError('wrong SPI USB dependencies')
    from usb.core import find, USBTimeoutError
    from usb.util import dispose_resources, get_langids, get_string
    from pyftdi.spi import SpiController
    import doihead_tsi
    root, = set(doihead_tsi.__path__)
    spi_pin.verify(Path(root))
    from doihead_tsi.spi_tsi import SPITSI
    from doihead_tsi.tsi import TSI

    # The upstream constructor configures an arbitrary URL, defaulting to /1.
    # Keep the pinned framing and use a prevalidated, already selected port.
    class BoardSPI(SPITSI):
        def __init__(self, port):
            TSI.__init__(self)
            self.spi = port

        def _read_bytes(self, addr, size):
            try:
                return super()._read_bytes(addr, size)
            except ValueError as exc:
                raise ValueError(f'invalid SPI response at {addr:#x}, check 0x88 marker') from exc

    devices = [d for d in find(find_all=True, idVendor=0x403, idProduct=0x6010)
               if (d.bus, d.address, d.port_numbers) == location]
    if len(devices) != 1:
        raise ValueError('missing or ambiguous FPGA USB device')
    device, = devices
    try:
        if identity(cfg) != location:
            raise ValueError('FPGA USB location changed')
        try:
            # Device.langids swallows USBError, including USBTimeoutError.
            languages = get_langids(device)
            if not languages:
                raise ValueError('no FPGA USB string languages')
            product = get_string(device, device.iProduct, languages[0])
            serial = get_string(device, device.iSerialNumber, languages[0])
            interface = device.get_active_configuration()[(1, 0)].bInterfaceNumber
        except USBTimeoutError as exc:
            raise TimeoutError('FPGA USB descriptor read timed out') from exc
        if (not product or product.replace(' ', '_') != 'SophiaLake_Bringup_Platform'
                or serial != cfg['serial'] or interface != 1):
            raise ValueError('stale or misdirected FPGA USB device')
        hz = cfg['clock_hz']
        controller = SpiController()
        try:
            controller.configure(device, interface=2, frequency=hz, latency=16)
            if controller.ftdi.get_latency_timer() != 16:
                raise ValueError('SPI latency timer did not read back 16 ms')
            if controller.frequency != hz:
                raise ValueError(f'FTDI cannot generate the confirmed {hz} Hz exactly')
            print('SPI', spi_pin.REVISION, cfg['usb_path'], 'channel B, latency 16 ms, Hz', hz, flush=True)
            yield BoardSPI(controller.get_port(cs=0, freq=hz, mode=0))
        finally:
            controller.close()
    finally:
        dispose_resources(device)
