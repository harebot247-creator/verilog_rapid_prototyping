"""Inverse hyperbolic tangent of a ratio: (x, y) -> atanh(y / x).

x in (0, 1), |y / x| <= 0.8.  atanh(y/x) = 0.5 * ln((x + y) / (x - y)), the
log-ratio used in e.g. LLR and gain computations.
"""

import numpy as np


def generate(samples, rng):
    x = rng.uniform(0.1, 0.999, samples)
    y = x * rng.uniform(-0.8, 0.8, samples)
    return dict(x=np.column_stack([x, y]), y=np.arctanh(y / x), ready=np.arange(1, samples + 1))
