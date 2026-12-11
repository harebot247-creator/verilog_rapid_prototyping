"""Unit vector: each 3-D input vector v becomes v / |v|."""

import numpy as np


def generate(samples, rng):
    v = rng.uniform(-1, 1, (samples, 3))
    v = v[np.linalg.norm(v, axis=1) > 0.25][:samples]
    while len(v) < samples:
        v = np.vstack([v, [0.5, -0.25, 0.125]])
    return dict(x=v, y=v / np.linalg.norm(v, axis=1, keepdims=True), ready=np.arange(1, samples + 1))
