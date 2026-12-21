# atlascc

The atlascc flow goes from [atlas-torchao](https://github.com/ucb-ee290c/atlas-torchao) (exports the FP8 model) → [model2MLIR](https://github.com/ucb-bar/model2MLIR) (turns the FX graph into MLIR) → [Merlin](https://github.com/ucb-bar/merlin) (splits the model into regions and manages the runtime) → [atlas-mlir](https://github.com/ucb-bar/atlas-mlir) (lowers the regions to Atlas instructions and host C) → [Baremetal-IDE](https://github.com/ucb-bar/Baremetal-IDE) (builds the RISC-V ELF) → a PCB, or simulation ([Spike](https://github.com/riscv-software-src/riscv-isa-sim) for the host, [penguin-perfmodel](https://github.com/ucb-ee194-tapeout/penguin-perfmodel) for Atlas).

## Setup

You need Linux x86-64 with Bash, Git, a package manager (conda, mamba, or micromamba), about 22 GB of disk space for setup and the examples, and network access. On bwrcix-1, an install used 16 GB right after setup, and an earlier walkthrough used 22,283 MB after the examples.

```bash
git clone https://github.com/ucb-bar/atlascc.git
cd atlascc
./setup.sh          # build the compiler, its dependencies, and Spike
source ./activate   # put atlascc on your PATH
```

Setup installs a CPU-only compiler stack from `locks/pip-compiler.txt`, tested with Torch 2.10.0+cpu and TorchAO 0.17.0. The standalone atlas-torchao pins Torch 2.11.0 and TorchAO 0.18.0. Setup installs atlas-torchao without its dependencies, so `pip check` fails on its unmet pins, and TorchAO skips its C++ extensions. Results with Torch 2.11.0 and TorchAO 0.18.0 are not measured.

### On [BWRC machines](https://github.com/ucb-ee194-tapeout/chipyard-lab/blob/main/lab1/chipyardlab.md#tour-of-bwrc-compute)

The shared launcher below still uses the compiler entry point. Use the checkout setup for the moved atlascc CLI until the shared install is updated and verified.

```bash
source /bwrcq/scratch/reednicolas/atlascc/activate
```

## Commands

`atlascc deploy EXPORT -o OUT` compiles an export into a fresh directory. By default it places the program in DDR. Use `--jtag` to place it in on-chip scratchpad and load it over JTAG.

Static linear chains with one 32-row BF16 input, complete K32 panels, optional ReLU, and complete output panels use one placed Merlin image.
Deploy checks each fixture against its sealed hardware replay and runs a one-byte input mutation.
Each kit includes the compile record in `kit/application/tiles/0/compile.json` and the placed checks in `kit/qualification/check.json`.
Use `atlascc run OUT --simulate` for fixture zero and `atlascc run OUT/fixtures/1 --simulate` for the second fixture.
A failed placement or check stops deployment.

Before linking the ELF, `deploy` checks the whole compiled program. The generated host C runs natively on the build machine, each Atlas launch runs in penguin-perfmodel (built with its RTL numerics), and the outputs must match, byte for byte, the exported device arithmetic evaluated independently from its atlas-torchao archive. That arithmetic includes the truncating BF16 bias add of an MXU1 Linear, so the framework's FX output can differ. No RTL run checks these images; claim hardware correctness only after RTL replay.

`atlascc run OUT --simulate` runs a deployment in simulation (Spike for the host, penguin-perfmodel for Atlas). Live PCB runs require a JTAG deployment, a declared OpenOCD build, and an accessible UART device. Set `NOV_OPENOCD` to the executable path. The runner expects the board UART at `/dev/serial/by-id/usb-FTDI_Dual_RS232-HS-if01-port0`.

```bash
python examples/export_k32.py out/k32-export   # quantize the K32 PyTorch module to FP8 and export it
atlascc deploy out/k32-export -o out/k32       # compile, check the host C on the build machine and Atlas code in penguin-perfmodel, build the ELF
atlascc run out/k32 --simulate
```

For a live PCB run with OpenOCD and the board UART available:

```bash
atlascc deploy out/k32-export -o out/k32-jtag --jtag
atlascc run out/k32-jtag
```

More examples, two MLPs, two MLPs around a host cumsum, a Llama attention layer, and a frozen TorchAO Linear, run from `sources/atlas-mlir` by atlas-mlir's [examples README](https://github.com/reed-nicolas/atlas-mlir/blob/wip/atlas-contracts/examples/README.md#setup).

## Your own kernel

For models already supported by atlas-torchao, use the [`atq` CLI](https://github.com/ucb-ee290c/atlas-torchao/pull/22).

For your own PyTorch module, use `examples/export_k32.py` as a template for `examples/export_my_kernel.py`. Pass a factory function that returns your module and at least two distinct fixed-shape input cases to atlas-torchao's [`export_module`](https://github.com/ucb-ee290c/atlas-torchao/blob/main/src/scripts/tile_flow/export_module.py). Then deploy and run the export.

```bash
python examples/export_my_kernel.py out/kernel-export
atlascc deploy out/kernel-export -o out/kernel
atlascc run out/kernel --simulate
```

## Manual CI

From a checkout on any BWRC machine, this check builds a fresh install, deploys K32 and K64 for DDR and K32 for JTAG through the penguin-perfmodel check, runs their ELFs in simulation (Spike and penguin-perfmodel), and runs the tests.

```bash
scripts/ci.sh /absolute/new/folder
```

To include the relocated OpenOCD test, which is skipped otherwise, install the pinned OpenOCD with conda and pass its path. Use conda here: mamba leaves out the relocation records the OpenOCD check reads.

```bash
conda create -y -p /absolute/openocd -c conda-forge --override-channels 'openocd=0.12.0=h6376dc9_0'
ATLAS_TEST_OPENOCD_RELOCATED=/absolute/openocd/bin/openocd scripts/ci.sh /absolute/new/folder
```

On bwrcix-1 with that fixture, every step passed: setup, the three deployments and their simulations, and all 124 tests.
