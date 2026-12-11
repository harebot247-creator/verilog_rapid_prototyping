"""Root-raised-cosine matched filter and decimation for a complex receiver.

The input is a complex baseband stream at SPS samples per symbol.  It is
filtered by the root-raised-cosine pulse (roll-off beta, span symbols, unit
DC gain) and every SPS-th output is kept: y[m] = (h * x)[m*SPS + SPS - 1].
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
SPS, BETA, SPAN = P["sps"], P["beta"], P["span"]


def taps():
    t = (np.arange(SPAN * SPS + 1) - SPAN * SPS / 2) / SPS
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - BETA)) + 4 * BETA * t * np.cos(np.pi * t * (1 + BETA))) / (np.pi * t * (1 - (4 * BETA * t) ** 2))
    h[np.abs(t) < 1e-12] = 1 + BETA * (4 / np.pi - 1)
    edge = np.abs(np.abs(4 * BETA * t) - 1) < 1e-12
    h[edge] = BETA / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * BETA)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * BETA)))
    return h / np.sum(h)


def generate(samples, rng):
    samples -= samples % SPS
    nsym = samples // SPS + SPAN
    sym = (rng.choice([-1, 1], nsym) + 1j * rng.choice([-1, 1], nsym)) * 0.5
    up = np.zeros(nsym * SPS, complex)
    up[::SPS] = sym
    tx = signal.lfilter(taps() * SPS, 1.0, up)[:samples]
    x = tx * np.exp(2j * np.pi * 0.001 * np.arange(samples)) + 0.03 * (rng.normal(size=samples) + 1j * rng.normal(size=samples))
    x = 0.95 * x / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))
    y = signal.lfilter(taps(), 1.0, x)[SPS - 1::SPS]
    return dict(x=x, y=y, ready=np.arange(1, len(y) + 1) * SPS)
