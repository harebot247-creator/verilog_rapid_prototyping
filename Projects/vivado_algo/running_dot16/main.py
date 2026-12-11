"""Running dot product of vector pairs of length K.

Each input sample is a pair (a[i], b[i]); every K samples form one pair of
vectors.  Output i is the partial dot product sum_{j<=i} a[j] * b[j] within
the current vector (it restarts at every vector), so every K-th output is a
complete dot product.
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
K = P["K"]


def generate(samples, rng):
    samples -= samples % K
    ab = rng.uniform(-1, 1, (samples, 2))
    y = np.cumsum((ab[:, 0] * ab[:, 1]).reshape(-1, K), axis=1).ravel()
    return dict(x=ab, y=y, ready=np.arange(1, samples + 1))
