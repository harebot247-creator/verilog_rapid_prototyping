"""Rotate a 3-D vector by a unit quaternion: v' = q v q* (q = (w, x, y, z)).

Each input sample is (w, x, y, z, vx, vy, vz); the output is the rotated vector.
"""

import numpy as np


def qmul(a, b):
    w1, x1, y1, z1 = a.T
    w2, x2, y2, z2 = b.T
    return np.column_stack([w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
                            w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
                            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
                            w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2])


def rotate(q, v):
    conj = q * np.array([1, -1, -1, -1])
    return qmul(qmul(q, np.column_stack([np.zeros(len(v)), v])), conj)[:, 1:]


def generate(samples, rng):
    q = rng.normal(size=(samples, 4))
    q /= np.linalg.norm(q, axis=1, keepdims=True)
    v = rng.uniform(-1, 1, (samples, 3))
    return dict(x=np.column_stack([q, v]), y=rotate(q, v), ready=np.arange(1, samples + 1))
