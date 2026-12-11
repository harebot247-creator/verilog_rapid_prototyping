"""Rectangular to polar: each complex sample z becomes (|z|, angle(z)).

The angle is in radians, (-pi, pi].  Inputs have |Re z|, |Im z| < 1.
"""

import numpy as np


def generate(samples, rng):
    r = rng.uniform(0.2, 1, samples)       # well away from the origin, where the angle is defined
    z = r * np.exp(1j * rng.uniform(-np.pi, np.pi, samples))
    z = z / np.maximum(1, np.maximum(np.abs(z.real), np.abs(z.imag)) / 0.999)
    y = np.column_stack([np.abs(z), np.angle(z)])
    groups = {"magnitude": np.tile([True, False], samples), "angle": np.tile([False, True], samples)}
    return dict(x=z, y=y, ready=np.arange(1, samples + 1), groups=groups, primary="magnitude")
