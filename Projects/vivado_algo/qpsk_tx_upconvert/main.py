"""QPSK/16-QAM transmitter: root-raised-cosine pulse shaping and up-conversion.

Symbols are zero-stuffed to SPS samples per symbol, filtered by the
root-raised-cosine pulse (roll-off beta, span symbols, peak tap 1) and moved
to the carrier f0 (cycles per sample); the output is the real IF signal
    y[n] = Re((h * upsample(s))[n] exp(2j pi f0 n)).
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
SPS, BETA, SPAN, F0 = P["sps"], P["beta"], P["span"], P["f0"]


def taps():
    t = (np.arange(SPAN * SPS + 1) - SPAN * SPS / 2) / SPS
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - BETA)) + 4 * BETA * t * np.cos(np.pi * t * (1 + BETA))) / (np.pi * t * (1 - (4 * BETA * t) ** 2))
    h[np.abs(t) < 1e-12] = 1 + BETA * (4 / np.pi - 1)
    edge = np.abs(np.abs(4 * BETA * t) - 1) < 1e-12
    h[edge] = BETA / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * BETA)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * BETA)))
    return h / np.max(np.abs(h))


def process(s):
    up = np.zeros(len(s) * SPS, complex)
    up[::SPS] = s
    u = signal.lfilter(taps(), 1.0, up)
    return np.real(u * np.exp(2j * np.pi * F0 * np.arange(len(u))))


def generate(samples, rng):
    n = max(1, samples // SPS)
    levels = np.array([-3, -1, 1, 3]) / 3 * 0.45
    s = rng.choice(levels, n) + 1j * rng.choice(levels, n)
    return dict(x=s, y=process(s), ready=np.repeat(np.arange(1, n + 1), SPS))
