"""Bilinear interpolation inside a grid cell.

Each input sample is (q00, q10, q01, q11, fx, fy): the four corner values and
the fractional position (fx, fy) in [0, 1).  With lerp(a, b, t) = a + t (b - a):
    y = lerp(lerp(q00, q10, fx), lerp(q01, q11, fx), fy)
"""

import numpy as np


def lerp(a, b, t):
    return a + t * (b - a)


def generate(samples, rng):
    q = rng.uniform(-1, 1, (samples, 4))
    f = rng.uniform(0, 1, (samples, 2))
    y = lerp(lerp(q[:, 0], q[:, 1], f[:, 0]), lerp(q[:, 2], q[:, 3], f[:, 0]), f[:, 1])
    return dict(x=np.column_stack([q, f]), y=y, ready=np.arange(1, samples + 1))
