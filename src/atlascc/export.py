"""Export a PyTorch model to a quantized FX graph for atlascc deploy."""
import copy
import os
from pathlib import Path

import torch

from atlas_mlir.torchao import activate


def export(model, inputs, out):
    """Quantize model with atlas-torchao and write it to out, a new folder.

    inputs holds two different example inputs of the same shape. For a model with several arguments, each is a tuple.
    """
    model = copy.deepcopy(model).to(torch.bfloat16)
    cases = [case if isinstance(case, tuple) else (case,) for case in inputs]
    cases = [tuple(x.to(torch.bfloat16) if x.is_floating_point() else x for x in case) for case in cases]
    if len({tuple(x.shape for x in case) for case in cases}) != 1:
        raise ValueError("the example inputs must have the same shape")

    def build():
        return model

    activate()
    from scripts.tile_flow.export_module import export_module
    from scripts.tile_flow.hw_fixtures import main as hw_fixtures

    # atlas-torchao reloads the graph in another process and gets the same bytes only with as many threads.
    os.environ["OMP_NUM_THREADS"] = "1"
    torch.set_num_threads(1)
    out = Path(out)
    export_module(build, cases, cases, algo="atlas_v1_awq_tile_static", out_dir=out)
    # Deploy needs these outputs, computed with the rounding of Atlas, for every convolution and compares others too.
    os.environ["CUDA_VISIBLE_DEVICES"] = ""  # hw_fixtures runs only on the CPU
    hw_fixtures(["--bundle", str(out), "--out", str(out / "hw"), "--units", "mxu1", "--no-compile"])
    print(f"wrote {out}")
