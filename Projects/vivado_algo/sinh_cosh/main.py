"""Hyperbolic cosine and sine: t -> (cosh t, sinh t) for t in [-pi/4, pi/4]."""

import numpy as np


def generate(samples, rng):
    t = rng.uniform(-np.pi / 4, np.pi / 4, samples)
    return dict(x=t, y=np.column_stack([np.cosh(t), np.sinh(t)]), ready=np.arange(1, samples + 1))
