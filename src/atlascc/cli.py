"""Deploy and run Atlas applications."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from atlas_mlir import deploy
from atlas_mlir.deployment_pmu import export_profile
from atlas_mlir.toolchain import ToolchainError, ToolFailure

from . import board, run
from .runner import tools
from .runner.tcl_rpc import TransportError
from .preflight import deployment_preflight


def _deploy_command(args):
    export = Path(args.export)
    if args.allow_retained or export.is_dir() and export_profile(export):
        # The retained provider captures with PyTorch's default CPU kernels. PyTorch reads this once, at its first computation.
        os.environ['ATEN_CPU_CAPABILITY'] = 'default'
    out = deploy.deploy(export=args.export, out=args.out, jtag=args.jtag,
                        allow_host_vector=args.allow_host_vector, runner_tools=tools(), allow_retained=args.allow_retained)
    if args.jtag:
        deployment_preflight(out)
    print(out)
    return 0


def _run_command(args):
    run.execute(args.out, simulate=args.simulate, volts=args.volts, mhz=args.mhz)
    return 0


def _board_command(args):
    board.command(args.action, args.volts, args.mhz)
    return 0


def _add_settings(parser):
    parser.add_argument('--volts', type=float, metavar='V', help='supply voltage (default: board.toml)')
    parser.add_argument('--mhz', type=float, metavar='MHZ', help='chip clock (default: board.toml)')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='atlascc', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    dp = commands.add_parser('deploy', help='package an export for DDR or JTAG', allow_abbrev=False)
    dp.add_argument('export', metavar='EXPORT')
    dp.add_argument('-o', dest='out', metavar='OUT', required=True, help='fresh deployment directory')
    dp.add_argument('--jtag', action='store_true', help='place in scratchpad for JTAG (default: DDR)')
    dp.add_argument('--allow-host-vector', action='store_true', help='allow host vector code without Saturn qualification')
    dp.add_argument('--allow-retained', action='store_true',
                    help='permit the retained provider when an authored capture rule refuses the export')
    dp.set_defaults(run=_deploy_command)
    rp = commands.add_parser('run', help='run in Spike or on a board with a supported transport', allow_abbrev=False)
    rp.add_argument('out', metavar='OUT')
    rp.add_argument('--simulate', action='store_true', help='run offline in Spike')
    _add_settings(rp)
    rp.set_defaults(run=_run_command)
    bp = commands.add_parser('board', help='switch, program, and reset the chip board', allow_abbrev=False)
    bp.set_defaults(run=_board_command, volts=None, mhz=None)
    actions = bp.add_subparsers(dest='action', required=True)
    for action, text in dict(on='switch the supply and the clock on', off='switch both off', status='show both',
                             flash='program the FPGA and check its link to the chip', reset='reset the chip').items():
        ap = actions.add_parser(action, help=text, allow_abbrev=False)
        if action == 'on':
            _add_settings(ap)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (OSError, ValueError, subprocess.SubprocessError, ToolchainError, ToolFailure, TransportError) as error:
        print(f'atlascc: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
