"""Circular cross-correlation of two complex streams, block by block, via FFTs.

Each input sample is a pair (x[n], y[n]); every N samples form one block.
c = ifft(fft(x) * conj(fft(y))) (numpy's ifft, with its 1/N):
c[k] = sum_n x[n + k] conj(y[n]) (indices mod N).  The peak of |c| is the
delay of x relative to y.
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
N = P["N"]


def generate(samples, rng):
    frames = -(-samples // N)
    x = np.empty((frames, N), complex)
    y = np.empty((frames, N), complex)
    for f in range(frames):
        ref = rng.normal(size=N) + 1j * rng.normal(size=N)
        delayed = np.roll(ref, rng.integers(0, N)) * np.exp(1j * rng.uniform(0, 6.3))
        a = delayed + rng.uniform(0.1, 1.0) * (rng.normal(size=N) + 1j * rng.normal(size=N))
        x[f] = a * 0.95 / np.max(np.abs(a))
        y[f] = ref * 0.95 / np.max(np.abs(ref))
    c = np.fft.ifft(np.fft.fft(x, axis=1) * np.conj(np.fft.fft(y, axis=1)), axis=1)
    return dict(x=np.column_stack([x.ravel(), y.ravel()]), y=c.ravel(),
                ready=np.repeat((np.arange(frames) + 1) * N, N))
