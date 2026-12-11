"""Cosine and sine of an angle: theta (radians, [-pi, pi)) -> (cos theta, sin theta)."""

import numpy as np


def generate(samples, rng):
    theta = rng.uniform(-np.pi, np.pi, samples)
    return dict(x=theta, y=np.column_stack([np.cos(theta), np.sin(theta)]), ready=np.arange(1, samples + 1))
