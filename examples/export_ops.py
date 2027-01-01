"""Export small models with random weights and inputs.

python examples/export_ops.py OUT          export every model, each to OUT/NAME
python examples/export_ops.py OUT NAME     export one model
"""
import math
import sys
from pathlib import Path

import torch
from torch import nn
from torch.nn import GELU, Conv2d, Linear, MaxPool2d, ReLU, Sequential, SiLU, ZeroPad2d
from torch.nn.functional import relu, silu
from transformers.models.llama.modeling_llama import LlamaAttention, LlamaConfig

from atlascc.export import export

torch.manual_seed(0)


class Bias(nn.Module):
    def __init__(self, width):
        super().__init__()
        self.bias = nn.Parameter(torch.randn(width))

    def forward(self, x):
        return x + self.bias


class Affine(nn.Module):
    """Scale and shift each channel, like a batch norm."""

    def __init__(self, channels):
        super().__init__()
        self.scale = nn.Parameter(torch.rand(1, channels, 1, 1))
        self.shift = nn.Parameter(torch.rand(1, channels, 1, 1))

    def forward(self, x):
        return x * self.scale + self.shift


class Model(nn.Module):
    """A function of its layers and inputs."""

    def __init__(self, function, *layers):
        super().__init__()
        self.function = function
        self.layers = nn.ModuleList(layers)

    def forward(self, *inputs):
        return self.function(*self.layers, *inputs)


def quick_gelu(fc, x):
    x = fc(x)
    return x * torch.sigmoid(1.702 * x)


def rope(fc, x, cos, sin):
    q = fc(x).view(1, 24, 8, 64).transpose(1, 2)
    return q * cos + torch.cat([-q[..., 32:], q[..., :32]], dim=-1) * sin


def attention(layer, x, cos, sin, mask):
    return layer(x, (cos[0], sin[0]), mask)[0]


def rope_tables(length):
    angles = torch.outer(torch.arange(length), 10000 ** (-torch.arange(0, 64, 2) / 64)).repeat(1, 2)
    return angles.cos()[None, None], angles.sin()[None, None]


llama = LlamaConfig(hidden_size=128, num_attention_heads=2, attn_implementation="eager")
causal_mask = torch.full((1, 1, 64, 64), torch.finfo(torch.bfloat16).min).triu(1)

# Every model with its inputs. A shape stands for a random input.
MODELS = {
    # Linear layers and convolutions
    "k32": (Sequential(Linear(32, 32), ReLU()), (32, 32)),
    "k64": (Sequential(Linear(64, 32), ReLU()), (32, 64)),
    "torchao_linear": (Sequential(Linear(32, 64)), (32, 32)),
    "qlinear": (Sequential(Linear(2048, 256, bias=False)), (1, 64, 2048)),
    "qlinear_k32": (Sequential(Linear(32, 960)), (1, 32)),
    "qconv2d": (Sequential(Conv2d(32, 32, 3, stride=2, padding=1)), (1, 32, 49, 49)),
    "maxpool": (Sequential(ZeroPad2d((1, 2, 1, 2)), Conv2d(1, 32, 5, stride=2), MaxPool2d(3, 2)), (1, 1, 200, 200)),
    # Additions and multiplications
    "add_bias": (Sequential(Linear(768, 768, bias=False), Bias(768)), (1, 1024, 768)),
    "add_inputs": (Model(lambda fc, x, y: fc(x + y), Linear(512, 512)), (1, 77, 512), (1, 77, 512)),
    "add_residual": (Model(lambda fc, x, y: fc(x) + y, Linear(512, 512)), (1, 77, 512), (1, 77, 512)),
    "add_of_products": (Model(lambda fc, a, b, c, d: fc(a * b + c * d), Linear(2048, 256, bias=False)),
                        (1, 64, 2048), (1, 64, 2048), (1, 64, 2048), (1, 64, 2048)),
    "mul_inputs": (Model(lambda fc, x, y: fc(x * y), Linear(2048, 720, bias=False)), (1, 50, 2048), (1, 50, 2048)),
    "mul_gate": (Model(lambda fc, x, y: fc(x) * y, Linear(720, 2048, bias=False)), (1, 50, 720), (1, 50, 2048)),
    "mul_scalar": (Model(lambda fc, x: fc(x) * math.sqrt(960), Linear(960, 960, bias=False)), (1, 48, 960)),
    "affine": (Sequential(Conv2d(32, 32, 3, padding=1), Affine(32)), (1, 32, 25, 25)),
    "modulate": (Model(lambda fc, x, shift, scale: fc(x) * (1 + scale) + shift, Linear(512, 512)),
                 (1, 24, 512), (1, 1, 512), (1, 1, 512)),
    # Activations
    "relu": (Sequential(Conv2d(32, 32, 3, padding=1), ReLU()), (1, 32, 25, 25)),
    "relu_after_add": (Model(lambda conv, x: relu(conv(x) + x), Conv2d(32, 32, 3, padding=1)), (1, 32, 25, 25)),
    "relu_after_affine": (Sequential(Affine(32), ReLU(), Conv2d(32, 32, 3, stride=2, padding=1)), (1, 32, 49, 49)),
    "relu_after_residual": (Model(lambda conv, fc, x, y: fc(relu((conv(x) + y).flatten(1))),
                                  Conv2d(64, 128, 1, stride=2), Linear(6272, 2)), (1, 64, 13, 13), (1, 128, 7, 7)),
    "silu": (Sequential(Linear(720, 2048, bias=False), SiLU()), (1, 50, 720)),
    "silu_input": (Sequential(SiLU(), Linear(2048, 720, bias=False)), (1, 50, 2048)),
    "silu_after_cat": (Model(lambda fc, x, y: fc(silu(torch.cat([x, y], dim=-1))), Linear(4416, 3072)),
                       (1, 256), (1, 4160)),
    "gelu_tanh": (Sequential(Linear(512, 2048), GELU("tanh")), (1, 24, 512)),
    "gelu_tanh_input": (Sequential(GELU("tanh"), Linear(2048, 512)), (1, 24, 2048)),
    "quick_gelu": (Model(quick_gelu, Linear(512, 2048)), (1, 77, 512)),
    "qlinear_silu": (Sequential(Linear(32, 32, bias=False), SiLU()), (32, 32)),
    "qlinear_gelu_none": (Sequential(Linear(32, 32, bias=False), GELU()), (32, 32)),
    "qlinear_gelu_tanh": (Sequential(Linear(32, 32, bias=False), GELU("tanh")), (32, 32)),
    # Attention
    "rope": (Model(rope, Linear(512, 512)), (1, 24, 512), *rope_tables(24)),
    "attention": (Model(attention, LlamaAttention(llama, layer_idx=0)), (1, 64, 128), *rope_tables(64), causal_mask),
    # Two layers. The cumulative sum runs on Atlas along the last dimension and on the host along the first.
    "two_mlp": (Sequential(Linear(32, 32), ReLU(), Linear(32, 32), ReLU()), (32, 32)),
    "mlp_cumsum_mlp": (Model(lambda fc1, fc2, x: relu(fc2(relu(fc1(x)).cumsum(-1))), Linear(32, 32), Linear(32, 32)),
                       (32, 32)),
    "mlp_host_mlp": (Model(lambda fc1, fc2, x: relu(fc2(relu(fc1(x)).cumsum(0))), Linear(32, 32), Linear(32, 32)),
                     (32, 32)),
}


def main(out, *names):
    for name in names or MODELS:
        model, *inputs = MODELS[name]
        # atlas-torchao refuses a model whose groups of 32 outputs all have the same weight scale.
        for layer in model.modules():
            if isinstance(layer, (Linear, Conv2d)):
                for i, group in enumerate(layer.weight.data.split(32)):
                    group *= 2 ** (i % 3)
        torch.manual_seed(1)
        cases = [tuple(x if isinstance(x, torch.Tensor) else torch.randn(x) for x in inputs) for _ in range(2)]
        export(model, cases, Path(out) / name)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or not MODELS.keys() >= set(sys.argv[2:]):
        raise SystemExit(__doc__ + "\nNAME is one of " + ", ".join(MODELS))
    main(*sys.argv[1:])
