"""Circular autocorrelation of each block of N complex samples, via the spectrum.

r = ifft(|fft(x)|**2) per block (numpy's ifft, with its 1/N):
r[k] = sum_n x[n + k] conj(x[n]) (indices mod N).
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
N = P["N"]


def generate(samples, rng):
    frames = -(-samples // N)
    n = np.arange(N)
    x = np.empty((frames, N), complex)
    for f in range(frames):
        period = rng.integers(3, N // 4)
        motif = rng.normal(size=period) + 1j * rng.normal(size=period)
        block = np.resize(motif, N) * np.exp(2j * np.pi * rng.uniform(-0.05, 0.05) * n)
        block = block + rng.uniform(0.05, 0.5) * (rng.normal(size=N) + 1j * rng.normal(size=N))
        x[f] = block * 0.95 / np.max(np.abs(block))
    r = np.fft.ifft(np.abs(np.fft.fft(x, axis=1)) ** 2, axis=1)
    return dict(x=x.ravel(), y=r.ravel(), ready=np.repeat((np.arange(frames) + 1) * N, N))
