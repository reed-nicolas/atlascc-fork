"""The chip board: its supply, clock, FPGA, and reset, and the chip as a target of `atlascc run`.

Every command that switches the supply or the clock on switches both off again when it fails or is stopped.
"""
from contextlib import closing, contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import tomllib

from atlas_mlir.deploy import Refusal
from atlas_mlir_native import soc

from .runner import ddr, preflight
from .runner.run_kit import UART
from .runner.tcl_rpc import TransportError

LIMITS = dict(volts=(0.7, 1.0), mhz=(15, 500))  # what this chip has run at; not settings
AMPS = 1.0
TEXT = ('supply', 'clock', 'fpga', 'console', 'bitstream', 'vivado')
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP)
RUNNER = Path(__file__).parent / 'runner'
USB = Path('/sys/bus/usb/devices')
LOCK = '\0atlascc-board'  # one for every user of this computer, and it ends with the process that holds it
SPI_HZ = 30e6
BOOT_ADDRESS, MSIP, MTIMECMP, MTIME = 0x1000, 0x0200_0000, 0x0200_4000, 0x0200_BFF8
PATTERNS = [0xFFFFFFFF, 0, 0xAAAAAAAA, 0x55555555, 0x12345678, 0x80000001] + [1 << bit for bit in range(32)]
# The exit code writes tohost first and then reads 1 MiB to push the outputs out of the cache. This allows about 6,000
# cycles for each of its 16,384 lines.
EVICTION_CYCLES = 100_000_000


class Stopped(BaseException):
    """A signal. Not an Exception, so that no library on the way takes it for its own error."""


def settings(volts=None, mhz=None):
    """board.toml, with the voltage and clock of the command line over its own."""
    root = os.environ.get('ATLASCC_SOURCE_ROOT')
    if not root:
        raise Refusal('source ./activate first')
    path = Path(root) / 'board.toml'
    if not path.is_file():
        raise Refusal(f'{path} is missing; copy board.example.toml to it and fill it in (docs/board.md)')
    board = tomllib.loads(path.read_text())
    if board.keys() != {*TEXT, *LIMITS}:
        raise Refusal(f'{path}: missing or unknown settings: ' + ', '.join(sorted(board.keys() ^ {*TEXT, *LIMITS})))
    for name in TEXT:
        if not isinstance(board[name], str) or not board[name]:
            raise Refusal(f'{path}: {name} must be text')
    if not re.fullmatch('[A-Za-z0-9]+', board['fpga']):
        raise Refusal(f'{path}: fpga must be a USB serial number')
    board.update({name: value for name, value in dict(volts=volts, mhz=mhz).items() if value is not None})
    for name, (low, high) in LIMITS.items():
        if type(board[name]) not in (int, float) or not low <= board[name] <= high:
            raise Refusal(f'{name} is {board[name]!r}; this chip runs from {low} to {high}')
    return board


@contextmanager
def _instrument(address):
    """One new connection. Whatever goes wrong on it, also an unreadable reply, is a TransportError."""
    try:
        import pyvisa
        device = pyvisa.ResourceManager('@py').open_resource(address, open_timeout=5000, timeout=5000,
                                                             read_termination='\n')
        try:
            yield device
        finally:
            device.close()
    except TransportError:
        raise
    except Exception as error:
        raise TransportError(f'{address}: {error}') from error


def _enabled(device, query):
    reply = device.query(query).strip().lstrip('+').upper()
    if reply not in ('0', '1', 'OFF', 'ON'):
        raise TransportError(f'{query} answered {reply!r}')
    return reply in ('1', 'ON')


def _measure(supply):
    return dict(supply=_enabled(supply, 'OUTP?'), volts=float(supply.query('MEAS:VOLT? P6V')),
                amps=float(supply.query('MEAS:CURR? P6V')))


def state(board):
    """What the supply (E3631A, 6 V output) and the clock generator (81134A, channel 1) do now. Changes nothing."""
    with _instrument(board['supply']) as supply:
        found = _measure(supply)
    with _instrument(board['clock']) as clock:
        return found | dict(clock=_enabled(clock, 'OUTP1:POS?'), mhz=float(clock.query('FREQ?')) / 1e6)


def describe(found):
    return 'supply {} {volts:.4f} V {amps:.4f} A, clock {} {mhz:g} MHz'.format(
        *('on' if found[name] else 'off' for name in ('supply', 'clock')), **found)


def power_on(board):
    """Supply, then clock, each step read back; the clock never drives a chip without its supply."""
    volts, mhz = board['volts'], board['mhz']
    with _instrument(board['clock']) as clock:
        low, high, divider = (float(clock.query(query)) for query in ('VOLT1:LOW?', 'VOLT1:HIGH?', 'OUTP1:DIV?'))
        shape = clock.query('FUNC:MOD1?').strip()
        if not (abs(low) < 1e-3 and abs(high - 0.9) < 1e-3 and divider == 1 and shape.upper().startswith('SQU')):
            raise TransportError(f'clock channel 1 gives {low:g} to {high:g} V, mode {shape}, divider {divider:g}; '
                                 'set it to 0 to 0.9 V, SQUARE, divider 1')
        clock.write(f'FREQ {mhz * 1e6:.10g}')
        actual = float(clock.query('FREQ?')) / 1e6
        if not abs(actual - mhz) < 1e-3:
            raise TransportError(f'the clock is at {actual:g} MHz after {mhz:g} MHz was set')
        with _instrument(board['supply']) as supply:
            supply.write('*CLS')  # an interrupted command may have left an error
            supply.write(f'APPL P6V,{volts:.3f},{AMPS}')
            error = supply.query('SYST:ERR?').strip()
            limits = supply.query('APPL? P6V').strip().strip('"').split(',')
            if int(error.split(',')[0]) or not (len(limits) == 2 and abs(float(limits[0]) - volts) < 1e-3
                                                and abs(float(limits[1]) - AMPS) < 1e-3):
                raise TransportError(f'the supply did not take {volts:.3f} V, {AMPS} A: {limits}, {error}')
            supply.write('OUTP ON')
            time.sleep(0.5)
            found = _measure(supply)
        # The supply and its meter are within about 10 mV. At the current limit the voltage is not the one that was set.
        if not (found['supply'] and volts - 0.025 <= found['volts'] <= volts + 0.010 and found['amps'] < AMPS - 0.01):
            raise TransportError(f'the supply is {"on" if found["supply"] else "off"} and gives {found["volts"]:.4f} V and '
                                 f'{found["amps"]:.4f} A after {volts:g} V was set')
        clock.write('OUTP1:POS 1')
        if not _enabled(clock, 'OUTP1:POS?'):
            raise TransportError('the clock did not switch on')
    return state(board)


def power_off(board):
    """Clock, then supply. Each has its own connections, so that a dead one can't keep the other on."""
    left = {}
    for name, command, query in (('clock', 'OUTP1:POS 0', 'OUTP1:POS?'), ('supply', 'OUTP OFF', 'OUTP?')):
        for _ in range(3):
            try:
                with _instrument(board[name]) as device:
                    device.write(command)
                    if not _enabled(device, query):
                        left.pop(name, None)
                        break
                    left[name] = 'still on'
            except TransportError as error:
                left[name] = str(error)
            time.sleep(1)
    if left:
        raise TransportError('THE CHIP MAY STILL BE ON, switch it off by hand: '
                             + '; '.join(f'{name} {reason}' for name, reason in left.items()))


def _ignore_signals():
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)


@contextmanager
def lock():
    """This process is the only atlascc on the computer's board."""
    with socket.socket(socket.AF_UNIX) as owner:
        try:
            owner.bind(LOCK)
        except OSError:
            raise Refusal('another atlascc is using the board (ps -ef | grep atlascc)') from None
        yield


def _claimed(work):
    """Run `work` with the board locked. The first signal raises Stopped, later ones do nothing."""
    def stop(number, frame):
        _ignore_signals()
        raise Stopped(signal.Signals(number).name)
    with lock():
        previous = {number: signal.signal(number, stop) for number in SIGNALS
                    if signal.getsignal(number) != signal.SIG_IGN}  # nohup stays in force
        try:
            return work()
        except Stopped as error:
            raise TransportError(f'stopped by {error}') from None
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


def _off_after(board, work, *, keep=False):
    """Run `work`, then switch off; with `keep` only if it did not succeed.

    Takes a function, not a `with` block: a signal on the way into `__exit__` would skip the cleanup.
    """
    kept = False
    try:
        result = work()
        if keep:
            _ignore_signals()
            kept = True
        return result
    finally:
        if not kept:
            try:
                _ignore_signals()
            finally:
                power_off(board)


def _ready(board, *, on, fpga):
    """Refuse a board that somebody may be using, and one whose power is not as expected. Only reads."""
    found = state(board)
    if on and not (found['supply'] and found['clock']):
        raise Refusal(f'the chip is off ({describe(found)}); run atlascc board on')
    if on and not (found['volts'] <= LIMITS['volts'][1] + 0.010 and found['mhz'] <= LIMITS['mhz'][1]):
        raise Refusal(f'the chip is above its limits ({describe(found)}); run atlascc board off')
    if not on and (found['supply'] or found['clock']):
        raise Refusal(f'the chip is already on ({describe(found)}), so somebody may be using it; '
                      'if nobody is, run atlascc board off')
    if not Path(board['console']).is_char_device():
        raise Refusal(f'console {board["console"]} is not a serial port of this computer')
    if fpga and not Path(board['bitstream']).is_file():
        raise Refusal(f'bitstream {board["bitstream"]} is not a file')
    if fpga and not (Path(board['vivado']).is_absolute() and shutil.which(board['vivado'])):
        raise Refusal(f'vivado {board["vivado"]} is not the full path of a program')
    boards = [path.parent for path in USB.glob('*/serial') if path.read_text().strip() == board['fpga']]
    if fpga and len(boards) != 1:
        raise Refusal(f'FPGA {board["fpga"]} is not plugged into this computer')
    # The kernel names usbfs as the driver of an interface that a program has open through libusb, whoever runs it.
    if any(driver.resolve().name == 'usbfs' for path in boards for driver in path.glob('*:1.1/driver')):
        raise Refusal('another program has the SPI link of the FPGA open')
    preflight.bench(os.environ.get('NOV_OPENOCD', ''), board['console'])
    for _ in range(30):  # Vivado's hardware server stays for 20 s after the last program of the FPGA
        servers = preflight.listing(['pgrep', '-x', '-a', 'hw_server'])
        if servers.returncode == 1:
            break
        time.sleep(1)
    else:
        raise Refusal('the FPGA is in use: ' + servers.stdout.strip())


def _tool(command, seconds):
    """Run an external program in its own process group and scratch folder; returns what it printed."""
    name = Path(command[0]).name
    with tempfile.TemporaryDirectory(prefix='atlascc-board-', ignore_cleanup_errors=True) as work, \
            open(Path(work) / 'log', 'w+b') as log:  # a pipe would stay open as long as Vivado's hardware server
        process = subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            status = process.wait(seconds)
        except BaseException as error:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if isinstance(error, subprocess.TimeoutExpired):
                raise TransportError(f'{name} did not finish in {seconds} s') from None
            raise
        log.seek(0)
        text = log.read().decode(errors='replace')
    if status:
        raise TransportError(f'{name} failed with status {status}:\n' + '\n'.join(text.splitlines()[-8:]))
    return text


def _openocd(command):
    _tool([os.environ['NOV_OPENOCD'], '-c', 'gdb_port disabled; tcl_port disabled; telnet_port disabled',
           '-f', str(RUNNER / 'atlas-soc.cfg'), '-c', command + '; shutdown'], 30)


@contextmanager
def _spi(board):
    from pyftdi.usbtools import UsbTools
    from pyspitsi import SPITSI
    from pyuartsi import PyUARTSIError
    read = UsbTools.get_string

    def get_string(device, index):
        # PyFtdi reads the serial number of every FTDI chip, and this fails for one that this user may not open.
        try:
            return read(device, index)
        except ValueError:
            return ''
    UsbTools.get_string = staticmethod(get_string)
    try:
        with SPITSI(f'ftdi://ftdi:2232:{board["fpga"]}/2', SPI_HZ) as link:
            yield link
    except PyUARTSIError as error:
        raise TransportError(f'SPI link: {error}') from error
    finally:
        UsbTools.get_string = read


def _check_link(board):
    with _spi(board) as link:
        for pattern in PATTERNS:
            link.write_word(MTIMECMP, pattern)
            if (found := link.read_word(MTIMECMP)) != pattern:
                raise TransportError(f'the link to the chip changed {pattern:#010x} to {found:#010x}')
        before = link.read_word(MTIME)
        time.sleep(0.02)
        if not 0 < (link.read_word(MTIME) - before) % 2**32 < 10_000_000:
            raise TransportError('the timer of the chip does not run')


def _flash(board):
    """Program the FPGA while the chip is halted, then reset the chip and check the link between them."""
    _openocd('reset halt')
    text = _tool([board['vivado'], '-mode', 'batch', '-nojournal', '-nolog', '-source', str(RUNNER / 'flash.tcl'),
                  '-tclargs', board['fpga'], str(Path(board['bitstream']).resolve())], 180)
    if 'DONE=1' not in text.splitlines():
        raise TransportError('the FPGA did not start:\n' + '\n'.join(text.splitlines()[-8:]))
    _openocd('reset run')
    for attempt in range(3):
        try:
            return _check_link(board)
        except TransportError:
            if attempt == 2:
                raise
            time.sleep(1)


class Chip(ddr.Transport):
    """The chip over SPI TSI, with its DDR on the FPGA, its reset on JTAG, and its records on the UART."""

    def __init__(self, link, hz, console, journal):
        self.link, self.hz, self.console, self.journal = link, hz, console, journal

    def identify(self):
        # The program before may have left dirty cache lines, which would land on top of the new one.
        _openocd('reset run')
        memory = soc.SOC.memory_region('ddr')
        return dict(board=soc.IDENTITY, link='SPI', ddr=dict(address=memory.base, bytes=memory.capacity_bytes), session=None)

    def read(self, address, count):
        return self.link.read_bytes(address, count)

    def write(self, address, data):
        # The link writes whole words.
        end = address + len(data)
        data = self.read(address - address % 4, address % 4) + data + self.read(end, -end % 4)
        self.link.write_bytes(address - address % 4, data)

    def start(self, entry, tohost):
        self.tohost = tohost
        self.console.clear()
        self.link.write_longword(BOOT_ADDRESS, entry)
        self.link.write_word(MSIP, 1)

    def records(self, cycles, console, tag):
        text = self.console.records(cycles / self.hz, console, tag)
        deadline = time.monotonic() + 10
        while not self.link.read_longword(self.tohost):
            if time.monotonic() > deadline:
                raise TransportError('the program did not write its exit word')
            time.sleep(0.01)
        time.sleep(EVICTION_CYCLES / self.hz)
        return text


def run(board, logs, divisor, work):
    """`work` with the powered and programmed chip, which is off again afterwards however that ends."""
    hz = board['mhz'] * 1e6

    def powered():
        digest = hashlib.sha256(Path(board['bitstream']).read_bytes()).hexdigest()
        found = power_on(board)
        (logs / 'board.json').write_text(json.dumps(dict(board, bitstream_sha256=digest, measured=found), indent=2) + '\n')
        print('BOARD ' + describe(found), flush=True)
        _flash(board)
        with _spi(board) as link, closing(UART(board['console'], round(hz / (divisor + 1)))) as console:
            work(Chip(link, hz, console, logs / 'journal.json'))

    def claimed():
        _ready(board, on=False, fpga=True)
        _off_after(board, powered)
    _claimed(claimed)


def command(action, volts=None, mhz=None):
    """`atlascc board ACTION`."""
    board = settings(volts, mhz)
    steps = dict(on=power_on, flash=_flash, reset=lambda board: _openocd('reset run'))

    def show():
        print(describe(state(board)), flush=True)

    def step():
        steps[action](board)
        show()

    def claimed():
        if action in steps:
            _ready(board, on=action != 'on', fpga=action == 'flash')
            return _off_after(board, step, keep=True)
        if action == 'off':
            _ignore_signals()
            power_off(board)
        show()
    _claimed(claimed)
