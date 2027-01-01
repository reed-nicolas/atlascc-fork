# Deployments

## Export

[`atlascc.export.export`](../src/atlascc/export.py) quantizes a model with atlas-torchao and writes the quantized FX graph. It converts the model and its inputs to BF16, and the weights to FP8.

It needs two different example inputs of the same shape. If your model takes several arguments, make each input a tuple.

```python
export(MyModel(), [(x_1, mask_1), (x_2, mask_2)], "out/exports/my_model")
```

[`examples/export_ops.py`](../examples/export_ops.py) exports the small models. Without a name it exports all of them.

```bash
python examples/export_ops.py out/exports
```

## Deploy

```bash
atlascc deploy EXPORT -o OUT
```

`deploy` compiles the graph, places its operations on Atlas or on the host, and builds one program for each input. It checks each program before it finishes.

1. It runs the host code on your machine and the Atlas code in [penguin-perfmodel](https://github.com/ucb-ee194-tapeout/penguin-perfmodel).
2. Every output byte must match the outputs computed from the FX graph with the rounding of Atlas, which can differ from PyTorch.
3. It changes one byte of the input, and the output must change.

This check does not run the RTL or the chip.

| Option | Meaning |
| --- | --- |
| `-o OUT` | The output folder, which must not exist yet |
| `--jtag` | Put the program in on-chip memory and load it over JTAG. The default is DDR. |

| File in `OUT` | Contents |
| --- | --- |
| `deploy-status.json` | Whether the deployment finished, and the error if it did not |
| `check.json` | The result of the check |
| `kit/chip.elf` | The program |
| `kit/application/image-graph.json` | What runs on Atlas and what runs on the host, in order |
| `fixtures/1` | The same files for the second input |

## Run in simulation

```bash
atlascc run OUT --simulate              # first input
atlascc run OUT/fixtures/1 --simulate   # second input
```

The host code runs in [Spike](https://github.com/riscv-software-src/riscv-isa-sim) and the Atlas code in penguin-perfmodel. A good run ends with three lines.

| Line starts with | Meaning |
| --- | --- |
| `POSITIVE EXACT` | Every output byte is right |
| `NEGATIVE MISMATCH` | The run with one changed input byte gave another output, as it should |
| `RUN SIM PASS` | Both runs did what they should |

A deployment with `--jtag` prints only the last one.

## Run on the chip

### From DDR

This is the default. `OUT/kit/chip.elf` is a baremetal program that runs from DDR at `0x80000000`. `atlascc run` can't load it onto the chip yet, so load and start it with a TSI client, for example [PySPITSI](https://github.com/ucb-bar/pyspitsi/pull/1) over SPI.

The program prints one `ATLAS HASH` line for each output over UART, and then `ATLAS COMPLETE`. The run is right if each hash matches the file with the expected output.

```bash
sha256sum OUT/kit/reference/output_*.bin
```

### From on-chip memory

This is only for models that fit in on-chip memory. `atlascc run` loads the program over JTAG, runs it, and checks the outputs.

Set `NOV_OPENOCD` to the absolute path of one of the [supported OpenOCD builds](../src/atlascc/runner/openocd-builds.json). The UART must be at `/dev/serial/by-id/usb-FTDI_Dual_RS232-HS-if01-port0`.

```bash
atlascc deploy EXPORT -o OUT --jtag
atlascc run OUT
```

## Common problems

- **Setup stopped.** Run `./setup.sh` again.
- **`panel_not_collapsed_to_per_tensor`.** The model has random weights. atlas-torchao refuses a model whose groups of 32 outputs all have the same weight scale. Use trained weights, or make one group larger, for example with `model.fc.weight.data[:32] *= 4`.
- **`output must be fresh`.** The output folder exists. Delete it or choose another one.
- **`bound model execution refused`.** Read `exact.log`. If it ends with `negative byte flip did not influence a declared output`, the program is right, but your model ignores the input value that the check changed. For example, ReLU made it zero. Use other example inputs.
- **PyTorch warnings.** Warnings about a newer PyTorch, `torch.frombuffer`, and `LeafSpec` are expected.
- **`pip check` fails.** This is expected. atlas-torchao asks for a newer PyTorch and TorchAO than the versions that atlascc installs and tests.

## CI

This installs atlascc from scratch, deploys and simulates `k32` and `k64` (and `k32` with `--jtag`), and runs the tests. The folder must not exist yet.

```bash
scripts/ci.sh /absolute/new/folder
```
