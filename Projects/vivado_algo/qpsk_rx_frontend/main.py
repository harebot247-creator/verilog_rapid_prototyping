"""QPSK receiver front end: carrier-offset correction, matched filter, decimation.

z[n] = x[n] * exp(-2j pi cfo n), then the root-raised-cosine matched filter
(roll-off beta, span symbols, unit DC gain) and one sample per symbol:
y[m] = (h * z)[m SPS + SPS - 1].
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
SPS, BETA, SPAN, CFO = P["sps"], P["beta"], P["span"], P["cfo"]


def taps():
    t = (np.arange(SPAN * SPS + 1) - SPAN * SPS / 2) / SPS
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - BETA)) + 4 * BETA * t * np.cos(np.pi * t * (1 + BETA))) / (np.pi * t * (1 - (4 * BETA * t) ** 2))
    h[np.abs(t) < 1e-12] = 1 + BETA * (4 / np.pi - 1)
    edge = np.abs(np.abs(4 * BETA * t) - 1) < 1e-12
    h[edge] = BETA / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * BETA)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * BETA)))
    return h / np.sum(h)


def process(x):
    z = x * np.exp(-2j * np.pi * CFO * np.arange(len(x)))
    return signal.lfilter(taps(), 1.0, z)[SPS - 1::SPS]


def generate(samples, rng):
    samples -= samples % SPS
    nsym = samples // SPS
    sym = (rng.choice([-1, 1], nsym) + 1j * rng.choice([-1, 1], nsym)) * 0.5
    up = np.zeros(samples, complex)
    up[::SPS] = sym
    tx = signal.lfilter(taps() * SPS, 1.0, up)
    x = tx * np.exp(2j * np.pi * CFO * np.arange(samples)) + 0.02 * (rng.normal(size=samples) + 1j * rng.normal(size=samples))
    x = 0.95 * x / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))
    y = process(x)
    return dict(x=x, y=y, ready=(np.arange(len(y)) + 1) * SPS)
