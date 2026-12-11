"""Sine/cosine of a phase given in cycles: p in [-0.5, 0.5) -> (cos 2 pi p, sin 2 pi p).

A high-purity look-up oscillator: the phase is the input, so any phase
sequence (chirps, PSK) can be generated from it.
"""

import numpy as np


def generate(samples, rng):
    p = rng.uniform(-0.5, 0.5, samples)
    return dict(x=p, y=np.column_stack([np.cos(2 * np.pi * p), np.sin(2 * np.pi * p)]),
                ready=np.arange(1, samples + 1))
