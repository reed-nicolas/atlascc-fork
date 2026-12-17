#!/usr/bin/env python3
"""Validate a sealed pair, replay its captured simulation, or run with an approved board profile."""
import argparse
import hashlib
import multiprocessing
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import select
import termios
from tsi import output_seconds, run_loader, TIMEOUT_PHASES, port, estimate, spi_estimate

MODEL = '6184baa9c659e76b5cc6c053dfd2dac0b04f77b9'
ARMS = {'positive': 'EXACT', 'negative': 'MISMATCH'}
DENIED = re.compile('hammer|vlsi|tstech16[ci]', re.I)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def path(value):
    p = Path(value).absolute()
    require(not DENIED.search(str(p)) and '..' not in p.parts, 'restricted or relative parent path')
    for part in reversed([p, *p.parents]):
        require(not part.is_symlink(), 'symlink refused')
    return p


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate(root, m):
    require(m['revisions']['ATLAS_PENGUIN_ROOT'] == MODEL and
            m['transport'] in ('uart_tsi', 'jtag'), 'unsupported model or transport')
    for name, sha in m['files'].items():
        require(re.fullmatch(r'[\w.-]+', name) and digest(path(root/name).read_bytes()) == sha, 'changed '+name)
    essential = {'positive.elf', 'negative.elf', 'check.json'}
    essential.update(['loader.json', 'soc.json'] if m['transport'] == 'uart_tsi' else ['atlas-soc.cfg'])
    require(essential <= m['files'].keys(), 'missing package files')
    check = json.loads((root/'check.json').read_bytes())
    require(check['model_revision'] == MODEL and check['byte_flip'] == m['flip'], 'wrong qualification')
    ddr = m['transport'] == 'uart_tsi'
    lo, hi = (0x80000000, 0xc0000000) if ddr else (0x8000000, 0x8010000)
    require(m['entry'] == lo and m['placement'] == ('oot_fixed_window' if ddr else 'onchip'), 'wrong placement')
    window = m['window']
    require(window['address'] == (0x90000000 if ddr else 0x200c0000), 'unexpected window')
    end = window['address'] + window['bytes']
    require(end <= (hi if ddr else 0x20180000), 'window overflow')
    for addr, start, size, length, flags in m['loads']:
        require(0 <= size <= length and (lo <= addr < addr+length <= min(hi, window['address'])
                or window['address'] <= addr < addr+length <= end), 'ELF exceeds board capacity')
    if ddr:
        require(any(a <= m['tohost'] and m['tohost'] + 8 <= a+n and f & 2
                    for a, _, _, n, f in m['loads']), 'tohost outside writable memory')
    require(0 < m['timeout_cycles'] <= 12000000000, 'invalid cycle timeout')
    require(0 < m['max_polls'] <= 10000000, 'invalid poll bound')
    flip = m['flip']
    off = m['flip_offset']
    require([s+flip['address']-a for a, s, n, _, _ in m['loads'] if a <= flip['address'] < a+n] == [off],
            'input byte outside load')
    original = bytearray((root/'positive.elf').read_bytes())
    if ddr:
        for a, start, n, length, _ in m['loads']:
            if a <= m['tohost'] < a + length:
                i = m['tohost'] - a
                require(not any(original[start+i:start+min(n,i+8)]), 'initial tohost must be zero')
    require(original[off] == flip['before_byte'] != flip['after_byte'], 'wrong mutation')
    original[off] = flip['after_byte']
    require(digest(original) == m['files']['negative.elf'], 'negative ELF differs beyond declared input')
    for arm, verdict in ARMS.items():
        c, arm_info = check[arm], m['arms'][arm]
        if ddr:
            require(m['uart_tsi'] == estimate(m['loads']) and arm_info['estimated_load_seconds']
                    == m['uart_tsi']['estimated_seconds'], 'load budget mismatch')
        require(c['result'] == verdict and c['run_status'] == c['bind_status'] == 0 and
                c['launch_count'] == arm_info['launches'] > 0, 'unexecuted arm')
        require(len(c['outputs']) == len(m['outputs']) > 0, 'empty or missing output')
        for actual, row in zip(c['outputs'], m['outputs']):
            idx = row['index']
            require(row['id'] == actual['name'] and actual['sha256'] == arm_info['hashes'][row['id']]
                    == m['files'][f'{arm}-{idx}.bin'] and actual['expected_sha256'] == m['files'][f'positive-{idx}.bin'],
                    'output differs from qualification')
    require(m['arms']['positive']['hashes'] != m['arms']['negative']['hashes'], 'mutation is silent')


def parse(m, arm, raw, simulation=False):
    lines = raw.replace(b'\r\n', b'\n').decode('ascii').split('\n')
    require(len(lines) == 4 + len(m['outputs']) and lines[-2:] == ['ATLAS COMPLETE', ''], 'bad UART framing')
    status = re.fullmatch(r'ATLAS STATUS 0 CYCLES ([0-9]+)', lines[0])
    device = re.fullmatch(r'ATLAS DEVICE CYCLES ([0-9]+) RETIRED ([0-9]+) LAUNCHES ([0-9]+)', lines[1])
    require(status and device, 'missing counters or failing status')
    host = int(status[1])
    cycles, retired, launches = map(int, device.groups())
    expected = m['arms'][arm]
    require(all(0 < n < 2**64 for n in (host, cycles, retired)) and launches == expected['launches'],
            'invalid counters or incomplete execution')
    if simulation:
        require((cycles, retired) == (expected['cycles'], expected['retired']), 'Spike counters differ from Penguin')
    for row, line in zip(m['outputs'], lines[2:-2]):
        name = row['id']
        require(line == f"ATLAS HASH {name} {row['role']} {expected['hashes'][name]}",
                f'{arm} unexpected output {name}')
    return dict(verdict=ARMS[arm], atlas_cycles=cycles, atlas_retired=retired, host_rdcycle=host, launches=launches)


def bounded(argv, timeout, log, pump=None):
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        deadline = time.monotonic() + timeout
        while pump and proc.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('loader wall timeout')
            pump(min(.05, left))
        code = proc.wait(timeout=max(0, deadline - time.monotonic()))
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
        raise
    check_exit(code)


def check_exit(code):
    if code in TIMEOUT_PHASES:
        raise TimeoutError(TIMEOUT_PHASES[code] + ' timeout, see loader log')
    require(code == 0, 'loader failed, see loader log')


def _tsi_worker(args, log_fd):
    os.dup2(log_fd, 1)
    os.dup2(log_fd, 2)
    run_loader(args)


def bounded_tsi(args, timeout, log, pump):
    # Linux, single-threaded parent. Only the child imports PyUSB and opens the FTDI.
    worker = multiprocessing.get_context('fork').Process(target=_tsi_worker, args=(args, log.fileno()))
    deadline = time.monotonic() + timeout
    worker.start()
    try:
        while worker.is_alive():
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('TSI loader wall timeout')
            pump(min(.05, left))
        check_exit(worker.exitcode)
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join(5)
        if worker.is_alive():
            raise TimeoutError('TSI worker cleanup timeout')
        worker.close()


def transport(m, profile):
    # Existing sealed DDR images name their original UART qualification path.
    if m['transport'] == 'jtag':
        return 'jtag'
    link = profile.get('ddr_transport', 'uart_tsi')
    require(link in ('uart_tsi', 'spi_tsi'), 'select a confirmed DDR transport')
    return link


def live(root, m, arm, profile, logdir):
    from uart import UART
    link = transport(m, profile)
    require(profile['package'] in ('A2', 'A3') and type(profile['default_clock_hz']) is int
            and 0 < profile['default_clock_hz'] <= 0xffffffff, 'unconfirmed hardware')
    cfg = profile[link]
    encoded = path(root/'manifest.json').read_bytes()
    require(json.loads(encoded) == m, 'manifest changed before load')
    uart_path = port(profile['uart0'], False)
    elf = path(root/(arm+'.elf'))
    entry = hex(m['entry'])
    budget = cfg['load_seconds']
    run_seconds = cfg['run_seconds']
    if link != 'jtag':
        # The sealed per-arm count scales the wait for examples and kits.
        if m['name'] not in ('decoder', 'tinyllama_k'):
            run_seconds = min(run_seconds, 300, max(30, 2 * m['arms'][arm]['launches']))
        passed = profile['chip_ddr_test_passed']
        require((passed is True or (passed is False and m['name'] == 'two_mlp'))
                and cfg['confirmed'] is True
                and profile['serial_tl_hz'] > 0 and
                profile['ddr_base'] == 0x80000000 and profile['usable_end'] >=
                max(a+n for a, _, _, n, _ in m['loads']), 'DDR path unconfirmed or too small')
        require(re.fullmatch('[0-9a-f]{64}', profile['bitstream_sha256']) and profile['config'], 'missing FPGA identity')
        require(cfg.get('boot') in ('entry_msip', 'msip_only'), 'unconfirmed boot sequence')
        if link == 'spi_tsi':
            import spi_link
            spi_link.identity(cfg)
            seconds = spi_estimate(m['loads'], cfg['clock_hz'], cfg['boot'])['estimated_seconds']
        else:
            require(cfg['baud'] == 921600 and port(cfg['port'], True) != uart_path, 'invalid UART-TSI port or baud')
            seconds = m['uart_tsi']['estimated_seconds']
        endpoint = json.dumps(cfg)
        require(budget > seconds, 'insufficient load budget')
        command = [endpoint, elf, m['files'][arm+'.elf'], str(budget), str(run_seconds), digest(encoded), link]
        budget += run_seconds + output_seconds(m)
    else:
        run_seconds = min(run_seconds, m['timeout_cycles']/profile['default_clock_hz'])
        exe = path(cfg['executable'])
        require(digest(exe.read_bytes()) == cfg['sha256'], 'unverified OpenOCD')
        require(re.fullmatch(r'[\w./-]+', str(elf)), 'unsafe Tcl path')
        command = [exe, '-c', 'gdb_port disabled; tcl_port disabled; telnet_port disabled',
                   '-f', root/'atlas-soc.cfg', '-c', f'init; reset halt; load_image {elf}; '
                   f'verify_image {elf}; resume {entry}; shutdown']
    baud = round(profile['default_clock_hz'] / (m['settings']['uart_divisor']+1))
    require(baud > 0, 'invalid UART clock')
    print(f"{m['name']} {arm} expected run within {run_seconds} s after load (timeout)", flush=True)
    uart = UART(str(uart_path), baud)
    try:
        uart.clear()
        with (logdir/(arm+'.loader')).open('xb') as stream, (logdir/(arm+'.uart')).open('xb') as transcript:
            require(digest(elf.read_bytes()) == m['files'][arm+'.elf'], 'ELF changed before load')
            try:
                supervise = bounded if link == 'jtag' else bounded_tsi
                supervise(command, budget, stream, lambda left: uart.receive(left, transcript))
            except BaseException:
                # Preserve any bytes still queued at failure without masking the loader error.
                try:
                    end = time.monotonic() + .15
                    while (left := end - time.monotonic()) > 0 and uart.receive(left, transcript):
                        pass
                except (OSError, ValueError):
                    pass
                raise
            return uart.records(run_seconds if link == 'jtag' else min(2, run_seconds), transcript)
    finally:
        uart.close()


def confirm_reset(seconds=120, arm=''):
    require(sys.stdin.isatty(), 'reset unconfirmed')
    fd = sys.stdin.fileno()
    termios.tcflush(fd, termios.TCIFLUSH)
    print(arm, 'Reset to fresh ROM wait per board procedure, then type READY within 120 s.', flush=True)
    deadline = time.monotonic() + seconds
    blocking = os.get_blocking(fd)
    os.set_blocking(fd, False)
    try:
        for expected in b'READY\n':
            left = deadline - time.monotonic()
            require(left > 0 and select.select([fd], [], [], left)[0], 'reset unconfirmed')
            require(os.read(fd, 1) == bytes([expected]), 'reset unconfirmed')
    finally:
        os.set_blocking(fd, blocking)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('case')
    ap.add_argument('--root', type=Path, default=Path('images'))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--live', type=Path, help='confirmed profile JSON, opens hardware')
    mode.add_argument('--check', action='store_true', help='offline integrity check only')
    args = ap.parse_args()
    require(re.fullmatch(r'[a-z0-9_-]+', args.case), 'invalid case')
    base = path(args.root)
    root = path(base/args.case)
    raw = path(root/'manifest.json').read_bytes()
    seal = json.loads(path(base/'index.json').read_bytes())[args.case]
    require(digest(raw) == seal, 'manifest drift')
    m = json.loads(raw)
    require(m['name'] == args.case, 'case mismatch')
    validate(root, m)
    if args.check:
        print('CHECKED', args.case, m['transport'], 'both arms, references and one-byte mutation')
        return
    profile = None
    if args.live:
        profile = json.loads(path(args.live).read_bytes())
        cfg = profile[transport(m, profile)]
        for field in ('load_seconds', 'run_seconds'):
            require(type(cfg[field]) is int and 0 < cfg[field] <= 7200, 'invalid timeout')
        logdir = path(Path('runs')/f'{args.case}-{time.time_ns()}')
        logdir.mkdir(parents=True)
        (logdir/'profile.json').write_text(json.dumps(profile))
        print('LIVE', logdir, flush=True)
    results = {}
    for arm in ARMS:
        if profile and m['transport'] == 'uart_tsi':
            confirm_reset(arm=arm)
        if profile:
            data = live(root, m, arm, profile, logdir)
        else:
            require(arm+'.uart' in m['files'], 'no captured Spike UART, use --check for offline package evidence')
            data = (root/(arm+'.uart')).read_bytes()
        results[arm] = parse(m, arm, data, simulation=not profile)
        print('LIVE' if profile else 'SPIKE REPLAY', args.case, arm, MODEL[:7], json.dumps(results[arm]), flush=True)
    if profile:
        (logdir/'result.json').write_text(json.dumps(dict(manifest_sha256=seal, arms=results), indent=2)+'\n')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit(f'STOP {exc}')
