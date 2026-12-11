"""Softmax over each input vector of K logits: y = exp(x) / sum(exp(x))."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    x = rng.uniform(-P["x_range"], P["x_range"], (samples, P["K"]))
    e = np.exp(x)
    return dict(x=x, y=e / e.sum(axis=1, keepdims=True), ready=np.arange(1, samples + 1))
