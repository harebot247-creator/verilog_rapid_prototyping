"""Euclidean distance between two 3-D points per input sample (x1, y1, z1, x2, y2, z2)."""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def generate(samples, rng):
    p = rng.uniform(-P["range"], P["range"], (samples, 6))
    return dict(x=p, y=np.linalg.norm(p[:, :3] - p[:, 3:], axis=1), ready=np.arange(1, samples + 1))
