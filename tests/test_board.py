"""`atlascc run OUT` and `atlascc board` against a fake board, with one fault planted at a time.

Fake are the supply and the clock generator behind PyVISA, the FTDI controller below the real PySPITSI client with a
chip behind it, the UART (a pseudo terminal), and small programs in place of OpenOCD, Vivado, pgrep, and fuser. The
deployment is real and comes from ATLAS_DDR_DEPLOYMENT. Nothing here shows that the real board works.
"""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from atlascc import board, cli
from atlascc.runner import ddr, run_kit

SPEED = 10  # the fake board's clock, and atlascc's own waits for it, run this much faster
MHZ_500 = ['FREQ 500000000', 'APPL P6V,1.000,1.0', 'OUTP ON', 'OUTP1:POS 1']
OFF = ['OUTP1:POS 0', 'OUTP OFF']
TOOL = '#!/bin/bash\ncd {root}; name={name}; fault=$(cat $name.fault 2>/dev/null)\n'
OPENOCD = TOOL + '''[[ $1 = --version ]] && { echo "Open On-Chip Debugger fake"; exit; }
echo "$name ${@: -1}" >> log
[[ $fault = hang ]] && sleep 60
[[ $fault != fail ]]
'''
VIVADO = TOOL + '''echo "$name ${@: -2}" >> log
[[ $fault = hang ]] && sleep 60
echo "1 hw_server" > processes; (sleep 0.3; : > processes) &
[[ $fault = unprogrammed ]] && echo DONE=0 || echo DONE=1
[[ $fault != fail ]]
'''
PGREP = TOOL + 'grep -E -- "${{@: -1}}" processes\n'
FUSER = TOOL + 'grep -F -- "$1" users\n'


class Clock:
    monotonic = staticmethod(lambda: time.monotonic() * SPEED)
    sleep = staticmethod(lambda seconds: time.sleep(seconds / SPEED))


class Bench:
    """The whole fake board. `faults` changes what one part of it does; `log` keeps the order of everything."""

    def __init__(self, root, out, **faults):
        self.root, self.faults = root, faults
        self.supply, self.clock = dict(on=False, volts=0.0, error='-410,"Query INTERRUPTED"'), dict(on=False, hz=1e8)
        self.pages, self.pending, self.resets, self.errors = {}, [], 0, 0
        self.programs, self.stopped_reads = {}, faults.get('stopped_timer', 0)
        if out:
            for elf, folder in (('chip.elf', 'reference'), ('negative/chip.elf', 'negative/negative-evidence')):
                plan = ddr.plan(out / 'kit', elf)
                self.programs[elf] = plan, [(out / 'kit' / folder / f'output_{row["index"]:03d}.bin').read_bytes()
                                            for row in plan['hash_ranges']]
        self.master, slave = os.openpty()
        self.console = os.ttyname(slave)
        os.close(slave)
        for name in ('log', 'processes', 'users'):
            (root / name).touch()
        for name, text in dict(openocd=OPENOCD, vivado=VIVADO, pgrep=PGREP, fuser=FUSER).items():
            path = root / 'bin' / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text.replace('{root}', str(root)).replace('{name}', name).replace('{{', '{').replace('}}', '}'))
            path.chmod(0o755)
            if name in faults:
                (root / f'{name}.fault').write_text(faults[name])
        (root / 'processes').write_text(faults.get('processes', ''))
        (root / 'users').write_text(self.console + '\n' if faults.get('console_open') else '')
        (root / 'fpga.bit').write_bytes(b'bitstream')
        for name, serial, driver in (('1-1', 'FPGA1', 'usbfs' if faults.get('link_open') else 'ftdi_sio'), ('1-2', 'OTHER', 'usbfs')):
            (root / 'usb' / name / f'{name}:1.1').mkdir(parents=True)
            (root / 'usb' / name / 'serial').write_text(serial + '\n')
            (root / 'usb' / name / f'{name}:1.1/driver').symlink_to(root / 'drivers' / driver)
        self.settings = dict(supply='SUPPLY', clock='CLOCK', fpga='FPGA1', console=self.console,
                             bitstream=str(root / 'fpga.bit'), vivado=str(root / 'bin/vivado'), volts=1.0, mhz=500)
        self.write_settings()

    def write_settings(self, **changes):
        rows = {**self.settings, **changes}
        (self.root / 'board.toml').write_text(''.join(f'{key} = {json.dumps(value)}\n' for key, value in rows.items()
                                                      if value is not None))

    def note(self, line):
        with (self.root / 'log').open('a') as log:
            log.write(line + '\n')
        if line == self.faults.get('pause'):
            time.sleep(3)

    def log(self, *kinds):
        lines = (self.root / 'log').read_text().splitlines()
        return [line for line in lines if line.startswith(kinds)] if kinds else lines

    @property
    def power(self):
        return self.log('FREQ ', 'APPL ', 'OUTP')

    # The two instruments.
    def open_resource(self, address, **_):
        name = address.lower()
        self.note(f'open {name}')
        if self.faults.get(f'{name}_dead') or self.faults.get(f'{name}_dies') in self.log()[:-1]:
            raise OSError('no route to host')
        return SimpleNamespace(write=getattr(self, name + '_write'), query=getattr(self, name + '_query'), close=lambda: None)

    def supply_write(self, command):
        if command == '*CLS':
            self.supply['error'] = '+0,"No error"'
        elif command.startswith('APPL'):
            _, volts, amps = command.split(',')
            self.supply.update(volts=float(volts), limit=float(amps))
            self.supply['error'] = self.faults.get('supply_error', self.supply['error'])
        elif command == 'OUTP ON' or not self.faults.get('supply_stuck'):
            self.supply['on'] = command == 'OUTP ON'
        self.note(command)
        if command == 'OUTP ON' and self.faults.get('lost_reply'):
            raise OSError('the reply was lost')

    def supply_query(self, command):
        on, volts = self.supply['on'], self.faults.get('volts', self.supply['volts'] - 0.005)
        return {'OUTP?': self.faults.get('supply_reply', str(int(on))),
                'MEAS:VOLT? P6V': str(volts if on else 0.001), 'MEAS:CURR? P6V': str(self.faults.get('amps', 0.1) if on else -1e-4),
                'APPL? P6V': self.faults.get('setting', f'"{self.supply["volts"]:.6f},{self.supply.get("limit", 0):.6f}"'),
                'SYST:ERR?': self.supply['error']}[command]

    def clock_write(self, command):
        if command.startswith('FREQ'):
            self.clock['hz'] = self.faults.get('hz', float(command.split()[1]))
        elif not (command.endswith('1') and self.faults.get('clock_stays_off')):
            self.clock['on'] = command == 'OUTP1:POS 1'
        self.note(command)

    def clock_query(self, command):
        return {'FREQ?': str(self.clock['hz']), 'VOLT1:LOW?': str(self.faults.get('low', 0)), 'VOLT1:HIGH?': str(self.faults.get('high', 0.9)),
                'OUTP1:DIV?': str(self.faults.get('divider', 1)), 'FUNC:MOD1?': self.faults.get('shape', 'SQUAR'),
                'OUTP1:POS?': str(int(self.clock['on']))}[command]

    # The FTDI controller with the FPGA behind it. PySPITSI's own tests check the frames in more detail.
    ftdi = SimpleNamespace(is_connected=False)

    def configure(self, url, frequency):
        from pyftdi.usbtools import UsbTools
        UsbTools.get_string(None, 3)  # another FTDI chip, which this user may not open
        assert (url, frequency) == ('ftdi://ftdi:2232:FPGA1/2', 30e6)
        self.note('link opened')

    def get_port(self, cs, mode):
        return self

    def close(self):
        self.reply = b''

    def exchange(self, out, readlen, start, stop):
        if start:
            command, address, words = struct.unpack_from('<IQQ', out)
            if command:
                self.store(address, out[20:])
                self.reply = b'\x88'
            else:
                self.reply = b'\x88' + self.fetch(address, 4 * (words + 1))
            if self.faults.get('silent_link') or not (self.supply['on'] and self.clock['on']):
                self.reply = b''
        data, self.reply = self.reply[:readlen], self.reply[readlen:]
        return data.ljust(readlen, b'\0')

    def page(self, address):
        return self.pages.setdefault(address >> 12, bytearray(b'\xa5' * 4096)), address & 4095

    def fetch(self, address, count):
        if address == board.MTIME:
            self.stopped_reads -= 1
            return int(0 if self.stopped_reads >= 0 else Clock.monotonic() * 500e3).to_bytes(8, 'little')[:count]
        while self.pending and self.pending[0][0] < Clock.monotonic():
            self.store(*self.pending.pop(0)[1:])
        data = b''
        while len(data) < count:
            page, offset = self.page(address + len(data))
            data += page[offset:offset + count - len(data)]
        return data

    def store(self, address, data):
        if address == self.faults.get('bad_address'):
            data = bytes([data[0] ^ 1]) + data[1:]
        for start in range(0, len(data), 4096):
            part = data[start:start + 4096]
            page, offset = self.page(address + start)
            page[offset:offset + len(part)] = part[:4096 - offset]
            if len(part) > 4096 - offset:
                self.page(address + start + 4096 - offset)[0][:len(part) - 4096 + offset] = part[4096 - offset:]
        if address == board.MSIP:
            self.boot()

    # The chip.
    def boot(self):
        self.note('boot')
        resets = len(self.log('openocd reset run'))
        if resets == self.resets:
            return  # still in the program before
        self.resets = resets
        entry = int.from_bytes(self.fetch(board.BOOT_ADDRESS, 8), 'little')
        for name, (plan, outputs) in self.programs.items():
            loaded = all(ddr._sha(self.fetch(row['address'], row['bytes'])) == row['sha256'] for row in plan['rows'])
            if loaded and entry == plan['entry']:
                return self.execute(plan, self.programs['chip.elf'][1] if self.faults.get('ignores_input') else outputs)

    def execute(self, plan, outputs):
        fault = self.faults.get('program')
        if fault == 'hangs':
            return
        lines = ['ATLAS STATUS 0 CYCLES 1', 'ATLAS TICKS LOAD 1 START 2 WAIT 3 CALLS 7']
        ready = Clock.monotonic() + 0.1
        for row, data in zip(plan['hash_ranges'], outputs):
            wrong = bytes([data[0] ^ 1]) + data[1:]
            reported = wrong if fault in ('wrong output', 'wrong hash') else data
            lines.append(f'ATLAS HASH {row["id"]} {row["role"]} {ddr._sha(reported)}')
            self.pending.append((ready, row['address'], wrong if fault in ('wrong output', 'wrong byte') else data))
        raw = bytearray(44)
        fcntl.ioctl(self.master, 0x802c542a, raw)
        if abs(struct.unpack_from('I', raw, 40)[0] * 4340 / self.clock['hz'] - 1) < 0.01:
            os.write(self.master, ('\n'.join([*lines, 'ATLAS COMPLETE']) + '\n').encode())
        if fault != 'no exit word':
            self.store(plan['tohost'], (7 if fault == 'fails' else 1).to_bytes(8, 'little'))

    @contextlib.contextmanager
    def connected(self):
        import pyftdi.usbtools
        import pyspitsi.spi_tsi
        import pyvisa

        def no_string(*_):
            raise ValueError('The device has no langid')
        records, tool = run_kit.UART.records, board._tool
        path = f'{self.root / "bin"}:{os.environ["PATH"]}'
        with patch.dict(os.environ, ATLASCC_SOURCE_ROOT=str(self.root), NOV_OPENOCD=str(self.root / 'bin/openocd'), PATH=path), \
                patch.object(pyvisa, 'ResourceManager', lambda _: self), patch.object(board, 'time', Clock), \
                patch.object(board, 'USB', self.root / 'usb'), patch.object(board, 'LOCK', '\0' + str(self.root)[-100:]), \
                patch.object(pyspitsi.spi_tsi, 'SpiController', lambda: self), \
                patch.object(pyspitsi.spi_tsi, 'monotonic', Clock.monotonic), \
                patch.object(pyftdi.usbtools, 'usb_get_string', no_string), \
                patch.object(run_kit.UART, 'records', lambda uart, seconds, *rest: records(uart, seconds / SPEED, *rest)), \
                patch.object(board, '_tool', lambda command, seconds: tool(command, seconds / SPEED)), \
                patch.object(board.preflight, 'authenticate_openocd', lambda _: dict(banner='Open On-Chip Debugger fake')):
            yield self


def atlascc(*arguments):
    """The exit status and everything that was printed."""
    with contextlib.redirect_stdout(io.StringIO()) as text, contextlib.redirect_stderr(text):
        status = cli.main([str(argument) for argument in arguments])
    return status, text.getvalue()


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.count = 0
        self.out = Path(self.tmp.name) / 'out'
        source = Path(os.environ['ATLAS_DDR_DEPLOYMENT'])
        self.out.mkdir()
        shutil.copy(source / 'deploy-status.json', self.out)
        shutil.copytree(source / 'kit', self.out / 'kit')

    @contextlib.contextmanager
    def bench(self, *, on=False, **faults):
        self.count += 1
        root = Path(self.tmp.name) / f'bench-{self.count}'
        root.mkdir()
        bench = Bench(root, self.out, **faults)
        bench.supply['on'] = bench.clock['on'] = on
        try:
            with bench.connected():
                yield bench
        finally:
            os.close(bench.master)
            while bench.log('vivado') and (root / 'processes').read_text():  # its server still writes to this folder
                time.sleep(0.05)

    def refused(self, bench, *arguments, message):
        before = bench.supply['on'], bench.clock['on']
        status, text = atlascc(*arguments)
        self.assertEqual(status, 1, text)
        self.assertRegex(text, message)
        self.assertEqual([line for line in bench.log() if not line.startswith('open ')], [])
        self.assertEqual((bench.supply['on'], bench.clock['on']), before)

    def test_a_run_powers_programs_checks_and_switches_off(self):
        for mhz, volts, set_up in ((500, 1.0, MHZ_500),
                                   (450.5, 0.95, ['FREQ 450500000', 'APPL P6V,0.950,1.0', 'OUTP ON', 'OUTP1:POS 1'])):
            with self.subTest(mhz=mhz), self.bench() as bench:
                status, text = atlascc('run', self.out, '--volts', volts, '--mhz', mhz)
                self.assertEqual(status, 0, text)
                self.assertRegex(text, r'(?s)BOARD supply on .*POSITIVE EXACT \(SPI board\).*NEGATIVE MISMATCH.*\nRUN PASS ')
                self.assertEqual(bench.power, set_up + OFF)
                self.assertEqual(bench.log('openocd', 'vivado', 'boot'),
                                 ['openocd reset halt; shutdown', f'vivado FPGA1 {bench.root}/fpga.bit']
                                 + ['openocd reset run; shutdown'] * 2 + ['boot', 'openocd reset run; shutdown', 'boot'])
                record = json.loads((Path(text.rsplit('logs=', 1)[1].strip()) / 'board.json').read_text())
                self.assertEqual((record['volts'], record['mhz'], record['measured']['volts']), (volts, mhz, volts - 0.005))

    def test_values_outside_the_limits_reach_no_instrument(self):
        with self.bench() as bench:
            for option, value in (('--volts', '1.01'), ('--volts', '0.69'), ('--volts', 'nan'), ('--mhz', '501'), ('--mhz', '14'),
                                  ('--mhz', 'inf')):
                for command in (('run', self.out), ('board', 'on')):
                    with self.subTest(value=value, command=command[0]):
                        self.refused(bench, *command, option, value, message=f'{option[2:]} is .* this chip runs from')
            for change, message in ((dict(volts=1.2), 'volts is 1.2'), (dict(volts=True), 'volts is True'), (dict(mhz='500'), 'mhz is'),
                                    (dict(volts=None), 'unknown settings: volts'), (dict(volt=1.0), 'unknown settings: volt'),
                                    (dict(supply=11), 'supply must be text'), (dict(fpga='A/../B'), 'fpga must be')):
                with self.subTest(change=change):
                    bench.write_settings(**change)
                    self.refused(bench, 'run', self.out, message=message)
            (bench.root / 'board.toml').unlink()
            self.refused(bench, 'run', self.out, message='copy board.example.toml')
            self.assertEqual(bench.log(), [])

    def test_the_example_settings_are_complete(self):
        with self.bench() as bench:
            shutil.copy(Path(__file__).parents[1] / 'board.example.toml', bench.root / 'board.toml')
            self.assertEqual(board.settings().keys(), bench.settings.keys())

    def test_the_options_of_the_board_are_refused_where_they_do_nothing(self):
        with self.bench() as bench:
            self.refused(bench, 'run', self.out, '--simulate', '--volts', '0.9', message='for a run from DDR on the chip')

    def test_a_board_in_use_is_left_alone(self):
        for faults, message in ((dict(processes='7 hw_server\n'), 'FPGA is in use'), (dict(processes='7 openocd -f x\n'), 'bench process'),
                                (dict(console_open=True), 'UART ownership'), (dict(link_open=True), 'has the SPI link'),
                                (dict(supply_reply='?'), "answered '\\?'"), (dict(clock_dead=True), 'no route')):
            with self.subTest(faults=faults), self.bench(**faults) as bench:
                self.refused(bench, 'run', self.out, message=message)
        for part in ('supply', 'clock'):
            with self.subTest(on=part), self.bench() as bench:
                getattr(bench, part)['on'] = True
                for command in (('run', self.out), ('board', 'on')):
                    self.refused(bench, *command, message='already on')
                for action in ('flash', 'reset'):
                    self.refused(bench, 'board', action, message='the chip is off')
        with self.bench(on=True) as bench, socket.socket(socket.AF_UNIX) as other:
            other.bind(board.LOCK)
            for command in (('run', self.out), *(('board', action) for action in ('on', 'flash', 'reset', 'off', 'status'))):
                self.refused(bench, *command, message='another atlascc')
        for faults, hz in ((dict(volts=1.1), 5e8), (dict(), 6e8)):
            with self.subTest(faults=faults, hz=hz), self.bench(on=True, **faults) as bench:
                bench.supply['volts'], bench.clock['hz'] = 1.0, hz
                for action in ('flash', 'reset'):
                    self.refused(bench, 'board', action, message='above its limits')
        for setting, value, message in (('console', 'missing', 'not a serial port'), ('bitstream', 'missing', 'not a file'),
                                        ('vivado', 'bash', 'not the full path'), ('vivado', '/usr', 'not the full path'),
                                        ('fpga', 'missing', 'not plugged')):
            with self.subTest(setting=setting, value=value), self.bench() as bench:
                bench.write_settings(**{setting: value})
                self.refused(bench, 'run', self.out, message=message)

    def test_every_failure_after_power_on_ends_switched_off(self):
        rows = ddr.plan(self.out / 'kit')['rows']
        cases = [  # fault, message, what was switched before it was switched off
            (dict(high=1.2), 'set it to 0 to 0.9 V', 0), (dict(low=-0.5), 'gives -0.5 to', 0), (dict(divider=2), 'divider 2', 0), (dict(shape='PULS'), 'mode PULS', 0),
            (dict(hz=6e8), 'at 600 MHz after 500', 1), (dict(supply_error='-222,"Data out of range"'), 'did not take', 2),
            (dict(setting='"1.100000,1.000000"'), 'did not take', 2), (dict(setting='"1.000000,3.000000"'), 'did not take', 2),
            (dict(lost_reply=True), 'reply was lost', 3), (dict(supply_reply='0'), 'supply is off and gives', 3),
            (dict(volts=1.011), 'gives 1.0110 V', 3), (dict(volts=0.97), 'gives 0.9700 V', 3),
            (dict(volts='nan'), 'gives nan V', 3), (dict(amps=0.995), 'gives .* 0.9950 A', 3),
            (dict(clock_stays_off=True), 'clock did not switch on', 4),
            (dict(openocd='fail'), 'openocd failed', 4), (dict(openocd='hang'), 'openocd did not finish', 4),
            (dict(vivado='fail'), 'vivado failed', 4), (dict(vivado='hang'), 'vivado did not finish', 4),
            (dict(vivado='unprogrammed'), 'FPGA did not start', 4), (dict(silent_link=True), 'SPI link: timed out', 4),
            (dict(bad_address=board.MTIMECMP), 'link to the chip changed', 4), (dict(stopped_timer=99), 'timer of the chip', 4),
            (dict(bad_address=rows[0]['address']), 'load verification failed', 4),
            (dict(program='hangs'), 'UART completion timeout', 4), (dict(program='no exit word'), 'did not write its exit word', 4),
            (dict(program='fails'), 'exited with status 3', 4), (dict(program='wrong output'), 'output differs from the kit reference', 4),
            (dict(program='wrong hash'), 'differ from the UART hash', 4), (dict(program='wrong byte'), 'differ from the UART hash', 4),
            (dict(ignores_input=True), 'negative output .* differs', 4)]
        for faults, message, switched in cases:
            with self.subTest(faults=faults), self.bench(**faults) as bench:
                status, text = atlascc('run', self.out)
                self.assertEqual(status, 1, text)
                self.assertRegex(text, message)
                self.assertIn('RUN FAIL', text)
                self.assertEqual(bench.power, MHZ_500[:switched] + OFF)
                self.assertFalse(bench.supply['on'] or bench.clock['on'])

    def test_the_link_check_is_repeated(self):
        with self.bench(stopped_timer=4) as bench:
            self.assertEqual(atlascc('run', self.out)[0], 0)

    def test_a_write_changes_only_its_own_bytes(self):
        with self.bench(on=True) as bench, board._spi(bench.settings) as link:
            chip = board.Chip(link, 5e8, None, None)
            for address in range(0x80000ff8, 0x80001000):
                for count in (1, 2, 3, 5, 4096, 4103):
                    bench.pages.clear()
                    chip.write(address, bytes(count))
                    self.assertEqual(chip.read(address - 8, count + 16), b'\xa5' * 8 + bytes(count) + b'\xa5' * 8)

    def test_what_stays_on_fails_loudly_and_the_other_is_still_switched_off(self):
        for faults, message in ((dict(supply_stuck=True), 'supply still on'), (dict(clock_dies='boot'), 'clock CLOCK: no route'),
                                (dict(supply_dies='boot'), 'supply SUPPLY: no route')):
            with self.subTest(faults=faults), self.bench(**faults) as bench:
                status, text = atlascc('run', self.out)
                self.assertEqual(status, 1)
                self.assertRegex(text, 'THE CHIP MAY STILL BE ON.*' + message)
                self.assertIn('NEGATIVE MISMATCH', text)
                self.assertIn('RUN FAIL', text)
                self.assertEqual(bench.supply['on'], 'clock_dies' not in faults)
                self.assertEqual(bench.clock['on'], 'clock_dies' in faults)
        with self.bench(supply_stuck=True), patch.object(Path, 'write_text', side_effect=OSError('disk full')), \
                patch.object(cli.run, '_run_logs', lambda *_: Path(self.tmp.name)):
            self.assertRegex(atlascc('run', self.out)[1], 'THE CHIP MAY STILL BE ON')

        def closed(text):  # the terminal goes away during the run
            if text.startswith('RUN '):
                raise BrokenPipeError
        with self.bench(supply_stuck=True), contextlib.redirect_stdout(SimpleNamespace(write=closed, flush=lambda: None)), \
                self.assertRaisesRegex(board.Refusal, 'THE CHIP MAY STILL BE ON'):
            cli.run.execute(self.out)

    def test_single_steps_leave_the_chip_on_only_when_they_succeed(self):
        with self.bench() as bench:
            for action, switched in (('on', MHZ_500), ('flash', []), ('reset', []), ('status', []), ('off', OFF)):
                before = len(bench.power)
                status, text = atlascc('board', action)
                self.assertEqual(status, 0, text)
                self.assertEqual(bench.power[before:], switched)
                self.assertIn('supply off 0.0010 V' if action == 'off' else 'supply on 0.9950 V', text)
        for action, faults in (('on', dict(volts=1.1)), ('flash', dict(vivado='fail')), ('reset', dict(openocd='fail'))):
            with self.subTest(action=action), self.bench(on=action != 'on', **faults) as bench:
                self.assertEqual(atlascc('board', action)[0], 1)
                self.assertEqual(bench.power[-2:], OFF)
        for action, last in (('on', 'OUTP1:POS 1'), ('reset', 'openocd reset run; shutdown')):
            with self.subTest(action=action, last=last), self.bench(on=action != 'on', clock_dies=last) as bench:
                status, text = atlascc('board', action)  # the step works, and then the report of the voltage fails
                self.assertEqual(status, 1)
                self.assertIn('THE CHIP MAY STILL BE ON', text)
                self.assertFalse(bench.supply['on'])

    def test_only_the_first_signal_interrupts(self):
        def work():
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except board.Stopped:
                os.kill(os.getpid(), signal.SIGINT)  # would otherwise cut the cleanup short
                raise
        with self.bench(), self.assertRaisesRegex(board.TransportError, 'stopped by SIGTERM'):
            board._claimed(work)

    def test_signals_and_a_closed_terminal_end_switched_off(self):
        for pause, number in (('OUTP ON', signal.SIGINT), ('boot', signal.SIGTERM), ('boot', signal.SIGHUP), ('OUTP1:POS 0', signal.SIGQUIT), ('boot', signal.SIGTSTP),
                              ('boot', None)):
            with self.subTest(pause=pause, number=number):
                self.count += 1
                root = Path(self.tmp.name) / f'bench-{self.count}'
                root.mkdir()
                child = subprocess.Popen([sys.executable, __file__, str(root), str(self.out), pause],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.addCleanup(child.wait)
                self.addCleanup(child.kill)
                log, deadline = root / 'log', time.monotonic() + 60
                while not log.exists() or pause not in log.read_text().splitlines():
                    self.assertIsNone(child.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                text = ''
                if number is None:
                    child.stdout.close()
                else:
                    child.send_signal(number)
                    time.sleep(0.2)
                    child.send_signal(signal.SIGTERM)  # a second one, while it switches off
                    text = child.communicate(timeout=60)[0].decode()
                status = child.wait(60)
                lines = log.read_text().splitlines()
                self.assertEqual([line for line in lines if line in OFF], OFF, text)
                if pause != 'OUTP1:POS 0':  # by then the run has passed
                    self.assertNotEqual(status, 0, text)
                    if number:
                        self.assertIn(f'stopped by {number.name}', text)


if __name__ == '__main__':
    root, out, pause = sys.argv[1:]
    with Bench(Path(root), Path(out), pause=pause).connected():
        raise SystemExit(cli.main(['run', out]))
