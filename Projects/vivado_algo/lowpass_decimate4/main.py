"""Low-pass filter and decimate: keep every D-th sample of a windowed-sinc FIR.

h = firwin(numtaps, cutoff) (Hamming window, cutoff relative to Nyquist), the
signal is filtered from rest, and the last sample of every block of D is kept:
y[m] = (h * x)[m*D + D - 1].
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
D = P["decimation"]


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"])


def process(x):
    return signal.lfilter(taps(), 1.0, x)[D - 1::D]


def test_signal(rng, n):
    t = np.arange(n)
    x = sum(rng.uniform(0.05, 0.4) * np.cos(2 * np.pi * rng.uniform(0, 0.5) * t + rng.uniform(0, 6.3)) for _ in range(4))
    x = x + rng.normal(0, 0.05, n)
    return 0.95 * x / np.max(np.abs(x))


def generate(samples, rng):
    samples -= samples % D
    x = test_signal(rng, samples)
    y = process(x)
    return dict(x=x, y=y, ready=np.arange(1, len(y) + 1) * D)
