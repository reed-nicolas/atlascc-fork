"""Exercise the live runner against a deliberately slow loader and a busy PTY."""
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
import tty
import unittest
from unittest.mock import patch

import bench


class ConsoleTests(unittest.TestCase):
    def test_hung_hello(self):
        import tsi
        from unittest.mock import Mock
        for link in ('uart_tsi', 'spi_tsi'):
            with self.subTest(link=link):
                args = self.capture('two_mlp', link, passed=False)
                stalled = Mock()
                stalled.read_bytes.return_value = bytes(8)
                # Advance one simulated second per stalled tohost poll.
                with patch('tsi.time.monotonic', side_effect=range(4000)), patch('tsi.time.sleep'), \
                        self.assertRaisesRegex(TimeoutError, 'execution timeout'):
                    tsi.finish(stalled, {'tohost': 8}, 'positive', float(args[4]))
                self.assertEqual(float(args[4]), 30)
                self.assertLessEqual(stalled.read_bytes.call_count, 30)

    def test_kit_budget(self):
        for name, limit in [('qlinear', 30), ('attention', 104), ('gelu_tanh_after_bias', 300)]:
            with self.subTest(name=name), patch('builtins.print') as show:
                self.assertEqual(float(self.capture(name, 'spi_tsi')[4]), limit)
                self.assertIn(f'expected run within {limit} s', str(show.call_args))
        self.assertEqual(float(self.capture('attention', 'uart_tsi', run_seconds=10)[4]), 10)

    def test_first_ddr_pair(self):
        for link in ('uart_tsi', 'spi_tsi'):
            with self.subTest(link=link):
                self.capture('two_mlp', link, passed=False)
                with self.assertRaisesRegex(ValueError, 'DDR path'):
                    self.capture('decoder', link, passed=False)
                with self.assertRaisesRegex(ValueError, 'DDR path'):
                    self.capture('two_mlp', link, passed=False, confirmed=False)

    def test_model_budget(self):
        for name in ('tinyllama_k', 'decoder'):
            for link in ('uart_tsi', 'spi_tsi'):
                with self.subTest(name=name, link=link):
                    self.assertEqual(float(self.capture(name, link)[4]), 3600)
                    self.assertEqual(float(self.capture(name, link, run_seconds=7200)[4]), 7200)

    def test_stale_ready(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave) as terminal, patch('sys.stdin', terminal):
            os.write(master, b'READY\nREADY\n')
            with self.assertRaisesRegex(ValueError, 'reset unconfirmed'):
                bench.confirm_reset(.05)
            with patch('builtins.print', side_effect=lambda *a, **kw: os.write(master, b'READY\nREADY\n')):
                bench.confirm_reset(.1)
            with self.assertRaisesRegex(ValueError, 'reset unconfirmed'):
                bench.confirm_reset(.05)

    def capture(self, name, link, passed=True, **changes):
        root = Path('images', name).absolute()
        m = json.loads((root/'manifest.json').read_bytes())
        profile = json.loads(Path(bench.__file__).with_name('profile.example.json').read_bytes())
        profile.update(package='A2', default_clock_hz=500000000, uart0='fake', serial_tl_hz=10000000,
                       chip_ddr_test_passed=passed, config='TEST', ddr_base=0x80000000, usable_end=0xc0000000,
                       bitstream_sha256='0'*64, ddr_transport=link)
        cfg = profile[link]
        cfg.update(boot='entry_msip', confirmed=True, port='fpga', clock_hz=10000000)
        cfg.update(changes)
        with tempfile.TemporaryDirectory(dir='tmp') as d, patch('uart.UART'), patch('spi_link.identity'), \
                patch('bench.port', side_effect=lambda name, fpga: name), patch('bench.bounded_tsi') as run:
            bench.live(root, m, 'positive', profile, Path(d))
            return run.call_args.args[0]

    def test_boot(self):
        import tsi
        from unittest.mock import Mock
        for link in ('uart_tsi', 'spi_tsi'):
            for bad in (None, 'guess'):
                with self.subTest(link=link, boot=bad), self.assertRaisesRegex(ValueError, 'boot'):
                    self.capture('two_mlp', link, boot=bad)
        for boot in ('msip_only', 'entry_msip'):
            args = self.capture('two_mlp', 'uart_tsi', boot=boot)
            client = Mock()
            with patch('tsi.uart_connection') as connect, patch('tsi.program') as program, \
                    patch('tsi.finish'), patch('tsi.arm_timer'):
                tsi.load(*args)
                program.assert_called_once()
                self.assertEqual(program.call_args.args[-1], boot)
            tsi.program(client, b'', [], boot)
            self.assertEqual(client.write_longword.call_count, int(boot == 'entry_msip'))
            client.write_word.assert_called_once_with(0x02000000, 1)

    def test_partial_ready(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave) as terminal, patch('sys.stdin', terminal):
            tty.setraw(slave)
            with patch('builtins.print', side_effect=lambda *a, **kw: os.write(master, b'REA')), \
                    self.assertRaisesRegex(ValueError, 'reset unconfirmed'):
                bench.confirm_reset(.05)
            self.assertTrue(os.get_blocking(slave))
            with patch('builtins.print', side_effect=lambda *a, **kw: os.write(master, b'READY\n')):
                bench.confirm_reset(.1)

    def test_console_during_loader(self):
        root = Path('images/two_mlp').absolute()
        m = json.loads((root/'manifest.json').read_bytes())
        profile = dict(package='A2', default_clock_hz=100000000, uart0='fake', serial_tl_hz=10000000,
                       chip_ddr_test_passed=True, config='TEST', ddr_base=0x80000000, usable_end=0xc0000000,
                       bitstream_sha256='0'*64, uart_tsi=dict(port='fake2', baud=921600, boot='entry_msip', confirmed=True,
                                                             load_seconds=3, run_seconds=1))
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        bounded, popen = bench.bounded, subprocess.Popen
        for code in (0, 1):
            with self.subTest(code=code), tempfile.TemporaryDirectory(dir='tmp') as d:
                prefix = b'ATLAS STATUS 0 CYCLES 1\n'
                suffix = b'\nATLAS COMPLETE\n' if not code else b'partial'
                script = (f'import os, time; data={prefix!r}+b"x"*98304+{suffix!r}; '
                          f'assert os.write({master},data)==len(data); time.sleep(.05); exit({code})')

                def command(argv, timeout, *args):
                    return bounded([sys.executable, '-c', script], 2, *args)

                with patch('bench.bounded_tsi', command), \
                        patch('bench.port', lambda name, fpga: 'dummy' if fpga else os.ttyname(slave)), \
                        patch('subprocess.Popen', lambda *a, **kw: popen(*a, pass_fds=(master,), **kw)):
                    if code:
                        with self.assertRaisesRegex(ValueError, 'loader'):
                            bench.live(root, m, 'positive', profile, Path(d))
                    else:
                        bench.live(root, m, 'positive', profile, Path(d))
                self.assertEqual((Path(d)/'positive.uart').read_bytes(), prefix + b'x'*98304 + suffix)

    def test_loader_timeout_phase(self):
        # Exercise a blocking call in each phase in a separate process, including SIGALRM.
        for phase in ('load', 'execution', 'DDR output'):
            with self.subTest(phase=phase):
                code = """
import sys, time, signal, json
from unittest.mock import Mock
import tsi, pyuartsi
from bench import digest, path
phase = sys.argv[1]
root = path('images/two_mlp')
raw = (root/'manifest.json').read_bytes()
m = json.loads(raw)
client = Mock()
pyuartsi.UARTTSI = lambda *args: client
tsi.port = lambda *args: 'mock'
def stall(*args):
    time.sleep(5)
tsi.program = stall if phase == 'load' else lambda *args: None
if phase == 'execution':
    client.read_bytes.side_effect = stall
else:
    client.read_bytes.side_effect = lambda a,n: (1).to_bytes(8,'little') if a == m['tohost'] else stall()
timer = signal.setitimer
signal.setitimer = lambda kind,delay: timer(kind, min(.05,delay))
tsi.load(json.dumps(dict(port='fake',boot='entry_msip')),root/'positive.elf',m['files']['positive.elf'],1,.05,digest(raw))
"""
                result = subprocess.run([sys.executable, '-B', '-c', code, phase], capture_output=True,
                                        text=True, timeout=4, env=dict(os.environ, PYTHONPATH=os.pathsep.join(
                                            [str(Path(__file__).absolute().parent), str(Path('runtime').absolute())])))
                with self.assertRaisesRegex(TimeoutError, phase + ' timeout'):
                    bench.bounded([sys.executable, '-c', f'exit({result.returncode})'], 2, subprocess.DEVNULL)
                self.assertIn(phase + ' timeout', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
