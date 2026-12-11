"""2x2 MIMO zero-forcing equalizer with a known channel H.

Each input sample is the pair of received complex values r = H s + noise;
the output is the estimate s_hat = W r with W = inv(H) scaled so that its
largest entry has magnitude 1 (the scale is part of the output).
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def channel():
    h = np.array(P["channel"], float)
    return h[..., 0] + 1j * h[..., 1]


def equalizer():
    w = np.linalg.inv(channel())
    return w / np.max(np.abs(np.concatenate([w.real.ravel(), w.imag.ravel()])))


def generate(samples, rng):
    s = (rng.choice([-3, -1, 1, 3], (samples, 2)) + 1j * rng.choice([-3, -1, 1, 3], (samples, 2))) / 3
    r = s @ channel().T + 0.02 * (rng.normal(size=(samples, 2)) + 1j * rng.normal(size=(samples, 2)))
    r = r * 0.45 / np.max(np.maximum(np.abs(r.real), np.abs(r.imag)))
    return dict(x=r, y=r @ equalizer().T, ready=np.arange(1, samples + 1))
