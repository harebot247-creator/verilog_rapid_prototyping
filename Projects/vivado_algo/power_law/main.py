"""Power: y = x ** p per input sample (x, p), x in [0.25, 4), p in [-1, 1.5]."""

import numpy as np


def generate(samples, rng):
    x = rng.uniform(0.25, 3.99, samples)
    p = rng.uniform(-1, 1.5, samples)
    return dict(x=np.column_stack([x, p]), y=x ** p, ready=np.arange(1, samples + 1))
