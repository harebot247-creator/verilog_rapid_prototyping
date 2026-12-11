"""Phase-only normalization: each complex sample z becomes z / |z| (unit magnitude)."""

import numpy as np


def generate(samples, rng):
    z = rng.uniform(0.2, 0.99, samples) * np.exp(1j * rng.uniform(-np.pi, np.pi, samples))
    return dict(x=z, y=z / np.abs(z), ready=np.arange(1, samples + 1))
