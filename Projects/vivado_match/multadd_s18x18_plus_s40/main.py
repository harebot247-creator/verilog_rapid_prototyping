"""Multiply-add: y = a*b + c, exact, in 48-bit two's complement.

Each input sample is (a, b, c) with the widths in WIDTHS.
"""

import numpy as np

# params.yaml: widths


def generate(samples, rng):
    a, b, c = (rng.integers(-(1 << (w - 1)), 1 << (w - 1), samples, dtype=np.int64).astype(object) for w in widths)
    y = a * b + c
    return dict(x=np.column_stack([a, b, c]).astype(float), y=np.asarray(y, dtype=float),
                ready=np.arange(1, samples + 1))
