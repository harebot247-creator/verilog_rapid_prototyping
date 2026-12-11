"""Lorentzian line shape: y = 1 / (1 + ((x - x0) / gamma)**2)."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], samples)
    return dict(x=x, y=1 / (1 + ((x - P["x0"]) / P["gamma"]) ** 2), ready=np.arange(1, samples + 1))
