"""Received signal strength in dB: a moving-average power meter.

p[n] = (1/L) sum_{k=0}^{L-1} |x[n-k]|**2   (x = 0 before the first sample)
y[n] = 10 log10(p[n] + floor)
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
L = P["L"]


def generate(samples, rng):
    t = np.arange(samples)
    level = 10 ** (rng.uniform(-50, 0, samples // 256 + 1) / 20)          # power steps every 256 samples
    x = np.repeat(level, 256)[:samples] * np.exp(2j * np.pi * 0.05 * t) * 0.7
    x = x + np.repeat(level, 256)[:samples] * 0.2 * (rng.normal(size=samples) + 1j * rng.normal(size=samples))
    x = x * 0.95 / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))
    p = np.convolve(np.abs(x) ** 2, np.ones(L) / L)[:samples]
    return dict(x=x, y=10 * np.log10(p + P["floor"]), ready=np.arange(1, samples + 1))
