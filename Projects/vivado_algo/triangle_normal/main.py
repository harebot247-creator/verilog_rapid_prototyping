"""Unit surface normal of a triangle with vertices a, b, c (one triangle per sample):
n = cross(b - a, c - a) / |cross(b - a, c - a)|."""

import numpy as np


def generate(samples, rng):
    t = rng.uniform(-1, 1, (samples, 3, 3))
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    good = np.linalg.norm(n, axis=1) > 0.1          # skip near-degenerate triangles (normal undefined)
    t = np.concatenate([t[good], t[good]])[:samples]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    return dict(x=t.reshape(samples, 9), y=n / np.linalg.norm(n, axis=1, keepdims=True),
                ready=np.arange(1, samples + 1))
