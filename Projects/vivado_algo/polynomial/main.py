"""Polynomial evaluation: y = polyval(coefficients, x) (highest power first).

The default coefficients are a least-squares fit of sin(x) on [-pi, pi].
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], samples)
    return dict(x=x, y=np.polyval(P["coefficients"], x), ready=np.arange(1, samples + 1))
