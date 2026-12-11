"""Power spectrum in dB of consecutive blocks of N complex samples.

Y[k] = 10 log10(|FFT(x)[k]|**2 + floor) per block, natural frequency order.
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
        tones = sum(10 ** rng.uniform(-3, 0) * np.exp(2j * np.pi * (rng.uniform(-N / 2, N / 2) * n / N + rng.uniform()))
                    for _ in range(rng.integers(1, 6)))
        block = tones + rng.normal(0, 1e-3, N) + 1j * rng.normal(0, 1e-3, N)
        x[f] = block * 0.95 / np.max(np.abs(block))
    y = 10 * np.log10(np.abs(np.fft.fft(x, axis=1)) ** 2 + P["floor"])
    return dict(x=x.ravel(), y=y.ravel(), ready=np.repeat((np.arange(frames) + 1) * N, N))
