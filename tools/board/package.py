"""Publish just the scanned ELFs, exact outputs, counter receipts and their provenance."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from scan import checked, offset, require, scan
from tsi import estimate
from atlascc.runner.ddr import tohost
from bench import ARMS, MODEL, digest, validate, parse


def read(path):
    return json.loads(checked(path).read_bytes())


def revision(key):
    return subprocess.check_output(['git', '-C', os.environ[key], 'rev-parse', 'HEAD'],
                                   text=True, timeout=10).strip()


def package(out, archive):
    kit = out/'kit'
    status, c, info = map(read, [out/'deploy-status.json', out/'check.json', kit/'manifest.json'])
    dep = info['deployment']
    transport = status['transport']
    spi = transport == 'spi'
    require(transport in ('spi', 'jtag') and status['status'] == 'PACKAGED' and
            'host_vector_qualification' not in status, 'not a qualified package')
    require(dep['placement'] == ('oot_fixed_window' if spi else 'onchip'), 'placement')
    require(c['status'] == 'PASS' and c['negative']['first_mismatch'] and c['model_checkout']['numerics'] == 'rtl',
            'missing exactness witness')
    require(c['model_revision'] == c['model_checkout']['revision'] == MODEL and c['model_checkout']['clean']
            and c['independent_expected_unchanged'] and c['same_instruction_images']
            and c['same_application_library'], 'Penguin provenance')
    require(0 < dep['max_polls'] <= 10000000, 'unbounded wait')
    sources = {key: revision(key) for key in ('ATLAS_ROOT', 'ATLASCC_SOURCE_ROOT', 'ATLAS_PENGUIN_ROOT',
               'ATLAS_BAREMETAL_IDE', 'ATLAS_TORCHAO_ROOT', 'MERLIN_NATIVE_ROOT', 'LANE_M2M_ROOT')}
    require(sources['ATLAS_ROOT'] == os.environ['BOARD_BASE'] and sources['ATLAS_PENGUIN_ROOT'] == MODEL,
            'source revision mismatch')
    # Deployments were linked with atlascc #6 plus the instrumented harness.
    # Record the tool revision separately from the original compiler stack.
    sources['board_tools'] = sources['ATLASCC_SOURCE_ROOT']
    sources['ATLASCC_SOURCE_ROOT'] = 'cf81c6a32121b4cfd037d8964d6b0c7a65878ec6'
    flip = c['byte_flip']
    inp, = [r for r in dep['inputs'] if r['index'] == flip['input_index']]
    require(flip['changed_byte_count'] == 1 and inp['id'] == flip['input_name']
            and 0 <= flip['input_byte_offset'] < inp['bytes']
            and inp['address'] + flip['input_byte_offset'] == flip['address'], 'not an input mutation')
    files = {}
    record = dict(name=out.name, transport='uart_tsi' if spi else 'jtag', atlascc_transport=transport, placement=dep['placement'], settings=status['settings'],
                  window=dep['window'], host=dep['host_allocation'], max_polls=dep['max_polls'],
                  timeout_cycles=info['platform_assumptions']['timeout_cycles'],
                  revisions=sources, model_binary=c['model_checkout']['binary_sha256'],
                  flip=flip, files=files, arms={}, outputs=dep['hash_ranges'],
                  instrumentation={name: digest(Path(__file__).with_name(name).read_bytes())
                                   for name in ('counters.c', 'deploy.py')},
                  harness_sha256=digest((out/'objects/generated/harness.c').read_bytes()),
                  capture_sha256=digest((out/'capture/source.json').read_bytes()))

    def add(name, path, expected=None):
        raw = checked(path).read_bytes()
        files[name] = digest(raw)
        require(expected is None or files[name] == expected, f'hash drift {name}')
        (archive/name).write_bytes(raw)

    archive.mkdir(parents=True, exist_ok=True)
    add('check.json', out/'check.json')
    if spi:
        add('loader.json', kit/'loader-manifest.json')
        loader = read(kit/'loader-manifest.json')
        require(loader['soc']['identity'] == 'penguin_sophialake', 'unexpected board')
        add('soc.json', kit/'bench/soc.json', loader['soc']['sha256'])
    else:
        add('atlas-soc.cfg', kit/'bench/atlas-soc.cfg')
    for arm, verdict in ARMS.items():
        pos = arm == 'positive'
        a = c[arm]
        require(a['result'] == verdict and a['bind_status'] == a['run_status'] == 0
                and a['launch_count'] > 0, 'unexecuted arm')
        elf = kit/('chip.elf' if pos else 'negative/chip.elf')
        rows, _, images = scan(elf)
        require(len(images) == len({r['sha256'] for r in c['instruction_images']}), 'unscanned device image')
        require(rows[0][0] == dep['host_allocation']['address'], 'wrong host origin')
        if pos:
            record.update(loads=rows, entry=rows[0][0], image_count=len(images),
                          flip_offset=offset(rows, flip['address'], 1))
        require(rows == record['loads'] and len(images) == record['image_count'], 'arm geometry')
        meta = read(elf.parent/'manifest.json')['sizes']['chip']
        add(arm+'.elf', elf, meta['sha256'])
        if spi:
            exit_address = tohost(elf.read_bytes())
            require(exit_address and record.get('tohost', exit_address) == exit_address, 'missing tohost')
            record['tohost'] = exit_address
            record['uart_tsi'] = estimate(rows)
        if spi and pos:
            require(loader['image']['sha256'] == meta['sha256'] and loader['entry'] == record['entry'],
                    'loader/ELF mismatch')
        hashes = {}
        require(len(a['outputs']) == len(dep['hash_ranges']) > 0, 'missing outputs')
        for row, actual in zip(dep['hash_ranges'], a['outputs'], strict=True):
            idx = row['index']
            require((idx, row['id'], row['address'], row['bytes']) ==
                    (actual['index'], actual['name'], actual['address'], actual['bytes']), 'output geometry')
            path = kit/('reference' if pos else 'negative/negative-evidence')/f'output_{idx:03d}.bin'
            add(f'{arm}-{idx}.bin', path, actual['sha256'])
            require(files[f'positive-{idx}.bin'] == actual['expected_sha256'], 'reference changed')
            hashes[row['id']] = actual['sha256']
        record['arms'][arm] = dict(launches=a['launch_count'], cycles=a['total_cycles'],
                                   retired=a['total_instructions'], hashes=hashes)
        if spi:
            record['arms'][arm]['estimated_load_seconds'] = record['uart_tsi']['estimated_seconds']
        uart = out/'sim'/arm/'uart.log'
        if uart.exists():
            require(read(uart.parent/'run.json')['verdict'] == verdict, 'Spike failed')
            add(arm+'.uart', uart)
            parse(record, arm, uart.read_bytes(), simulation=True)
    validate(archive, record)
    (archive/'manifest.json').write_text(json.dumps(record, sort_keys=True, indent=2)+'\n')
    print(out.name, record['transport'], 'CLEAR', record['image_count'], 'images per arm', record['arms']['positive']['launches'],
          'launches EXACT MISMATCH', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dest', type=Path)
    parser.add_argument('outputs', nargs='+', type=Path)
    args = parser.parse_args()
    for src in args.outputs:
        package(checked(src), checked(args.dest)/src.name)
