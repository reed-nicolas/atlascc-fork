"""Run the real instrumented pair in Spike over atlascc's file-backed DDR."""
import json
import os
from pathlib import Path
import re
import sys
from atlascc.runner import ddr
from atlascc.runner.ddr_sim import SimulatedBoard
from atlas_mlir.chiprunner.kit_manifest import NumericalError
from scan import require, checked


class BenchSim(SimulatedBoard):
    def records(self, cycles, console, tag):
        raw = super().records(cycles, console, tag)
        # Preserve the full console for the bench parser. The stock DDR verifier
        # only accepts STATUS, HASH and COMPLETE and checks DDR independently.
        return re.sub(rb'^ATLAS DEVICE [^\n]*\n', b'', raw, count=1, flags=re.M)


def simulate(out):
    os.environ['ATLAS_BENCH_COUNTERS'] = '1'
    kit = out / 'kit'
    plan = ddr.plan(kit, simulate=True)
    sim = BenchSim(out / 'simulated', kit, plan['board'], plan['ddr'],
                   manifest_sha256=plan['manifest_sha256'])
    try:
        for arm in ('positive', 'negative'):
            log = out / 'sim' / arm
            try:
                ddr.execute(kit, sim, log, negative=arm == 'negative', simulate=True)
            except NumericalError:
                if arm != 'negative' or not (log / 'run.json').is_file():
                    raise
            result = json.loads((log / 'run.json').read_bytes())
            require(result['verdict'] == ('EXACT' if arm == 'positive' else 'MISMATCH'), 'wrong Spike verdict')
            print(arm, (log / 'uart.log').read_text())
    finally:
        sim.close()


if __name__ == '__main__':
    simulate(checked(sys.argv[1]))
