"""Frequency-modulated oscillator (numerically controlled oscillator).

Each input sample is an instantaneous frequency f[n] in cycles per sample,
in [-0.5, 0.5).  The oscillator phase accumulates the frequencies,
phi[n] = sum_{k<=n} f[k] (cycles), and the output is the complex tone
exp(2j pi phi[n]).
"""

import numpy as np


def generate(samples, rng):
    t = np.arange(samples)
    f = 0.1 + 0.08 * np.sin(2 * np.pi * t / rng.uniform(200, 900)) + 0.05 * np.sin(2 * np.pi * t / 37.0)
    f = np.where(rng.uniform(size=samples) < 0.01, rng.uniform(-0.5, 0.5, samples), f)   # occasional hops
    phi = np.cumsum(f)
    return dict(x=f, y=np.exp(2j * np.pi * phi), ready=np.arange(1, samples + 1))
