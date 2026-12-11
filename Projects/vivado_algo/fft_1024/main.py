"""Spectrum of consecutive blocks of N complex samples: X = FFT(x) per block.

The input is a stream of complex samples (|x| < 1).  Every N samples form one
block; the output is that block's N-point DFT in natural frequency order,
X[k] = sum_n x[n] exp(-2j pi k n / N), unnormalized.  With `inverse`, the
output is the inverse DFT, numpy's ifft (which includes the 1/N).
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
N = P["N"]
INVERSE = P.get("inverse", False)


def transform(blocks):
    return np.fft.ifft(blocks, axis=1) if INVERSE else np.fft.fft(blocks, axis=1)


def test_blocks(rng, frames):
    """A few tones (on and between bins) over a noise floor, |x| < 0.95."""
    n = np.arange(N)
    x = np.empty((frames, N), complex)
    for f in range(frames):
        tones = sum(rng.uniform(0.1, 1) * np.exp(2j * np.pi * (rng.uniform(-N / 2, N / 2) * n / N + rng.uniform()))
                    for _ in range(rng.integers(1, 5)))
        noise = rng.normal(0, rng.uniform(0.001, 0.2), N) + 1j * rng.normal(0, rng.uniform(0.001, 0.2), N)
        block = tones + noise
        x[f] = block * 0.95 / np.max(np.abs(block))
    return x


def generate(samples, rng):
    frames = -(-samples // N)
    x = test_blocks(rng, frames)
    return dict(x=x.ravel(), y=transform(x).ravel(), ready=np.repeat((np.arange(frames) + 1) * N, N))


if __name__ == "__main__":
    print(generate(4 * N, np.random.default_rng(0))["y"][:8])
