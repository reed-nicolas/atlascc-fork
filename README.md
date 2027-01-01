# atlascc

atlascc compiles PyTorch models for Atlas and runs them in simulation or on the chip.

PyTorch model → quantized FX graph → [model2MLIR](https://github.com/ucb-bar/model2MLIR) → [Merlin](https://github.com/ucb-bar/merlin) → [atlas-mlir](https://github.com/ucb-bar/atlas-mlir) → [Baremetal-IDE](https://github.com/ucb-bar/Baremetal-IDE) → simulation or chip

The examples use [atlas-torchao](https://github.com/ucb-ee290c/atlas-torchao) to make the quantized FX graph.

## Setup

You need x86-64 Linux, Git, conda or mamba, and 20 GB of disk space.

```bash
git clone https://github.com/ucb-bar/atlascc.git
cd atlascc
./setup.sh
source ./activate   # in every new shell
```

## Run a model

```bash
python examples/export_ops.py out/exports k32   # make the quantized FX graph
atlascc deploy out/exports/k32 -o out/k32       # compile and check it
atlascc run out/k32 --simulate                  # run it in simulation
```

It worked if the last line starts with `RUN SIM PASS`. You can replace `k32` with `attention` or any other model in [`examples/export_ops.py`](examples/export_ops.py).

## Use your own model

```bash
cp examples/my_model.example.py examples/my_model.py   # edit it to import your model and two example inputs
python examples/my_model.py
atlascc deploy out/exports/my_model -o out/my_model
atlascc run out/my_model --simulate
```

## More

[`docs/deployment.md`](docs/deployment.md) explains what `deploy` checks, the files it writes, runs on the chip, and common problems.
