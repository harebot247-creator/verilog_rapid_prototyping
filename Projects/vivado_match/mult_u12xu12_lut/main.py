"""Pipelined integer multiplier.

Each input sample is the pair (a, b) of integers (or just a, when B_CONST is
set and b is that constant).  The output is bits [OUT_HIGH:OUT_LOW] of the
exact product a*b, read as a two's complement number when either operand is
signed: no rounding, the low bits are simply dropped.
"""

import numpy as np

# params.yaml: a_bits, a_signed, b_bits, b_signed, out_high, out_low, b_const (or null)


def operand(rng, n, bits, signed):
    low, high = (-(1 << (bits - 1)), 1 << (bits - 1)) if signed else (0, 1 << bits)
    v = rng.integers(low, high, n).astype(object)
    v[:4] = [low, high - 1, 0, high - 1 if not signed else -1][:min(4, n)]
    return v


def target(a, b):
    product = a * b
    width = out_high - out_low + 1
    field = (product >> out_low) & ((1 << width) - 1)
    if a_signed or b_signed:
        field = np.where(field >= (1 << (width - 1)), field - (1 << width), field)
    return field


def generate(samples, rng):
    a = operand(rng, samples, a_bits, a_signed)
    b = np.full(samples, b_const, dtype=object) if b_const is not None else operand(rng, samples, b_bits, b_signed)[::-1]
    x = np.column_stack([a, b]) if b_const is None else a
    y = target(a, b)
    return dict(x=np.asarray(x, dtype=float), y=np.asarray(y, dtype=float), ready=np.arange(1, samples + 1))
