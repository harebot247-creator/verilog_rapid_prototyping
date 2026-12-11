"""Hyperbolic tangent from exponentials: y = (exp(2x) - 1) / (exp(2x) + 1)."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], samples)
    e = np.exp(2 * x)
    return dict(x=x, y=(e - 1) / (e + 1), ready=np.arange(1, samples + 1))
