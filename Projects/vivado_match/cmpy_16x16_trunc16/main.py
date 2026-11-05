"""Complex multiplier.

Each input sample is two complex numbers a and b (A_BITS / B_BITS bit two's
complement fractions); the output is the complex product a*b.  The exact
product has FULL_BITS bits; when OUT_BITS is smaller, the output keeps the
most significant OUT_BITS bits and truncates (rounds toward minus infinity)
the rest.
"""

import numpy as np

# params.yaml: a_bits, b_bits, out_bits, full_bits


def parts(rng, n, bits):
    return rng.integers(-(1 << (bits - 1)), 1 << (bits - 1), (n, 2), dtype=np.int64).astype(object)


def generate(samples, rng):
    a, b = parts(rng, samples, a_bits), parts(rng, samples, b_bits)
    a[:2] = [[-(1 << (a_bits - 1))] * 2] * 2
    b[:2] = [[-(1 << (b_bits - 1))] * 2, [(1 << (b_bits - 1)) - 1, -(1 << (b_bits - 1))]]
    re = a[:, 0] * b[:, 0] - a[:, 1] * b[:, 1]
    im = a[:, 0] * b[:, 1] + a[:, 1] * b[:, 0]
    drop = full_bits - out_bits
    y = np.column_stack([re, im])
    y = np.vectorize(lambda v: v >> drop, otypes=[object])(y)
    scale_in = 2.0 ** (max(a_bits, b_bits) - 1)
    out_frac = max(a_bits, b_bits) - 1 + min(a_bits, b_bits) - 1 - drop
    return dict(x=np.column_stack([a, b]).astype(float) / scale_in, y=y.astype(float) / 2.0 ** out_frac,
                ready=np.arange(1, samples + 1))
