"""Analytic signal from a real stream with an FIR Hilbert transformer.

h = remez(numtaps, [band_low, band_high], [1], type="hilbert") (sample rate 1),
numtaps odd, group delay G = (numtaps - 1) / 2:
    z[n] = x[n - G] + 1j * (h * x)[n]
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
G = (P["numtaps"] - 1) // 2


def taps():
    h = signal.remez(P["numtaps"], [P["band_low"], P["band_high"]], [1], type="hilbert")
    h[G % 2::2] = 0     # the ideal Hilbert transformer's taps at even distance from the centre are zero
    return h


def generate(samples, rng):
    t = np.arange(samples)
    x = sum(rng.uniform(0.05, 0.3) * np.cos(2 * np.pi * rng.uniform(0.06, 0.44) * t + rng.uniform(0, 6.3)) for _ in range(5))
    x = 0.95 * x / np.max(np.abs(x))
    delayed = np.concatenate([np.zeros(G), x[:-G]])
    return dict(x=x, y=delayed + 1j * signal.lfilter(taps(), 1.0, x), ready=np.arange(1, samples + 1))
