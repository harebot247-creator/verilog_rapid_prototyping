"""Affine transform of each input vector: y = A x + b, with a fixed matrix A and offset b."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
A = np.array(P["matrix"], float)
B = np.array(P["offset"], float)


def generate(samples, rng):
    x = rng.uniform(P["low"], P["high"], (samples, A.shape[1]))
    return dict(x=x, y=x @ A.T + B, ready=np.arange(1, samples + 1))
