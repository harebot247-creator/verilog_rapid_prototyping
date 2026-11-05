"""Multiply-add in one expression.

Each input sample carries the operands listed in PORTS (two's complement, the
widths in WIDTHS).  The output is INSTRUCTION evaluated exactly, kept in 48
bits two's complement (it never overflows for these widths):
    A*B+C, C-A*B, (D+A)*B
"""

import numpy as np

# params.yaml: instruction, ports, widths


def generate(samples, rng):
    ops = {}
    for port, bits in zip(ports, widths):
        v = rng.integers(-(1 << (bits - 1)), 1 << (bits - 1), samples, dtype=np.int64).astype(object)
        v[:2] = [-(1 << (bits - 1)), (1 << (bits - 1)) - 1][:min(2, samples)]
        ops[port] = v
    A, B, C, D = (ops.get(p) for p in "ABCD")
    y = {"A*B+C": lambda: A * B + C, "C-A*B": lambda: C - A * B, "(D+A)*B": lambda: (D + A) * B}[instruction]()
    x = np.column_stack([ops[p] for p in ports])
    return dict(x=x.astype(float), y=np.asarray(y, dtype=float), ready=np.arange(1, samples + 1))
