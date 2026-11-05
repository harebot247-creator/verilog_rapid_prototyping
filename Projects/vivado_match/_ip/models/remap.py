"""Bit permutation of each BITS-wide input word.

Output bit i is input bit PERMUTATION[i] (bit 0 is the least significant).
"""

import numpy as np

# params.yaml: bits, permutation


def generate(samples, rng):
    x = [int(v) for v in rng.integers(0, 1 << bits, samples, dtype=np.uint64)]
    y = [sum(((v >> src) & 1) << dst for dst, src in enumerate(permutation)) for v in x]
    return dict(x=np.array(x, dtype=float), y=np.array(y, dtype=float), ready=np.arange(1, samples + 1))
