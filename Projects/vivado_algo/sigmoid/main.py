"""Logistic sigmoid: y = 1 / (1 + exp(-x)) for every input sample."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], samples)
    return dict(x=x, y=1 / (1 + np.exp(-x)), ready=np.arange(1, samples + 1))
