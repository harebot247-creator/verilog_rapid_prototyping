"""Pipelined adder / subtracter.

Each input sample is (a, b), or just a when B_CONST is set and b is that
constant.  The output is a + b (mode add) or a - b (mode subtract), one bit
wider than the operands, so it never overflows.
"""

import numpy as np

# params.yaml: bits, signed, mode (add | subtract), b_const (or null)


def operand(rng, n, bits, signed):
    low, high = (-(1 << (bits - 1)), 1 << (bits - 1)) if signed else (0, 1 << bits)
    v = rng.integers(low, high, n, dtype=np.int64).astype(object)
    v[:3] = [low, high - 1, 0][:min(3, n)]
    return v


def generate(samples, rng):
    a = operand(rng, samples, bits, signed)
    b = np.full(samples, b_const, dtype=object) if b_const is not None else operand(rng, samples, bits, signed)[::-1]
    y = a + b if mode == "add" else a - b
    x = a if b_const is not None else np.column_stack([a, b])
    return dict(x=np.asarray(x, dtype=float), y=np.asarray(y, dtype=float), ready=np.arange(1, samples + 1))
