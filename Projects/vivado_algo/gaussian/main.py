"""Gaussian bump: y = exp(-x**2 / (2 sigma**2)) for every input sample."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], samples)
    return dict(x=x, y=np.exp(-x ** 2 / (2 * P["sigma"] ** 2)), ready=np.arange(1, samples + 1))
