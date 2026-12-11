"""Square root of every input sample, x in [0, 2)."""

import numpy as np


def generate(samples, rng):
    x = rng.uniform(0, 1.999, samples) ** 2 / 1.999      # dense near 0, where sqrt is steep
    return dict(x=x, y=np.sqrt(x), ready=np.arange(1, samples + 1))
