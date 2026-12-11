"""Polar to rectangular: each input sample (r, theta) becomes r * exp(1j * theta).

r is in [0, 1), theta in radians in [-pi, pi).  The output is the complex
sample (r cos theta, r sin theta).
"""

import numpy as np


def generate(samples, rng):
    r = rng.uniform(0, 0.999, samples)
    theta = rng.uniform(-np.pi, np.pi, samples)
    return dict(x=np.column_stack([r, theta]), y=r * np.exp(1j * theta), ready=np.arange(1, samples + 1))
