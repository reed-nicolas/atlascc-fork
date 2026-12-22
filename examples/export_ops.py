"""Write one of three small modules as an atlas-torchao bundle with two fixtures to OUT_DIR.

Usage: python examples/export_ops.py NAME OUT_DIR   (after source ./activate; OUT_DIR must not exist)

NAME is qlinear (a Linear of 2048 to 256), attention (a Llama attention layer with two heads), or
relu_after_residual (a strided convolution, a residual add, ReLU, and a Linear).
"""
import sys
from pathlib import Path

import torch
from torch import nn
from transformers.models.llama.modeling_llama import LlamaAttention, LlamaConfig

from export_k32 import export

BF16 = torch.bfloat16


class QLinear(nn.Module):
    def __init__(self):
        super().__init__()
        self.linear = nn.Linear(2048, 256, bias=False)

    def forward(self, x):
        return self.linear(x)


class Attention(nn.Module):
    def __init__(self):
        super().__init__()
        self.attn = LlamaAttention(LlamaConfig(hidden_size=128, num_attention_heads=2, num_key_value_heads=2,
                                               attn_implementation="eager"), layer_idx=0)

    def forward(self, x, cos, sin, mask):
        return self.attn(x, (cos[0, 0][None], sin[0, 0][None]), mask)[0]


class ReluAfterResidual(nn.Module):
    def __init__(self):
        super().__init__()
        self.skip = nn.Conv2d(64, 128, 1, stride=2)
        self.head = nn.Linear(6272, 2)

    def forward(self, x, y):
        return self.head(torch.relu((self.skip(x) + y).flatten(1)))


def varied(module):
    """Scale the weights by 1, 2, and 3 in turn for each 32 rows, since the bundle check refuses equal panel scales."""
    with torch.no_grad():
        for layer in module.modules():
            if isinstance(layer, (nn.Linear, nn.Conv2d)):
                for row in range(0, len(layer.weight), 32):
                    layer.weight[row:row + 32] *= 1 + row // 32 % 3
    return module.to(BF16)


def build_qlinear():
    return varied(QLinear())


def build_attention():
    return varied(Attention())


def build_relu_after_residual():
    return varied(ReluAfterResidual())


def draw(*shapes):
    """Two cases of seeded inputs, each drawn in FP32 and rounded to BF16."""
    generators = [torch.Generator().manual_seed(seed) for seed in (41, 42)]
    return [tuple(torch.randn(shape, generator=rng).to(BF16) for shape in shapes) for rng in generators]


def attention_cases():
    angles = torch.arange(64).float()[:, None] / 10000 ** (torch.arange(0, 64, 2).float() / 64)
    angles = torch.cat([angles, angles], dim=-1)[None, None]
    mask = torch.full((1, 1, 64, 64), torch.finfo(BF16).min, dtype=BF16).triu(1)
    return [(x, angles.cos().to(BF16), angles.sin().to(BF16), mask.clone()) for x, in draw((1, 64, 128))]


OPS = {
    "qlinear": (build_qlinear, lambda: draw((1, 64, 2048))),
    "attention": (build_attention, attention_cases),
    "relu_after_residual": (build_relu_after_residual, lambda: draw((1, 64, 13, 13), (1, 128, 7, 7))),
}

if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in OPS:
        raise SystemExit(__doc__)
    export(*OPS[sys.argv[1]], Path(sys.argv[2]))
