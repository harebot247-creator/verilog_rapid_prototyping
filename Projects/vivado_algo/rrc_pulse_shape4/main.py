"""Root-raised-cosine pulse shaping: complex symbols, upsampled by SPS.

Each input sample is a QPSK/16-QAM symbol.  The symbols are zero-stuffed to
SPS samples per symbol and filtered with a root-raised-cosine pulse (roll-off
beta, span symbols), scaled to a peak tap of 1:
    y = lfilter(h, 1, upsample(symbols, SPS)).
Output sample SPS*m + j belongs to symbol m.
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
SPS, BETA, SPAN = P["sps"], P["beta"], P["span"]


def rrc():
    t = (np.arange(SPAN * SPS + 1) - SPAN * SPS / 2) / SPS
    h = np.empty_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[i] = 1 + BETA * (4 / np.pi - 1)
        elif abs(abs(4 * BETA * ti) - 1) < 1e-12:
            h[i] = BETA / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * BETA)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * BETA)))
        else:
            h[i] = (np.sin(np.pi * ti * (1 - BETA)) + 4 * BETA * ti * np.cos(np.pi * ti * (1 + BETA))) / (np.pi * ti * (1 - (4 * BETA * ti) ** 2))
    return h / np.max(np.abs(h))


def taps():
    return rrc()


def generate(samples, rng):
    levels = np.array([-3, -1, 1, 3]) / 3 * 0.5
    sym = rng.choice(levels, samples) + 1j * rng.choice(levels, samples)
    up = np.zeros(samples * SPS, complex)
    up[::SPS] = sym
    y = signal.lfilter(taps(), 1.0, up)
    return dict(x=sym, y=y, ready=np.repeat(np.arange(1, samples + 1), SPS))
