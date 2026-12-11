"""AM envelope detector: |z| of a complex stream, low-pass filtered and decimated.

e[n] = |z[n]|,  y[m] = (h * e)[m D + D - 1],  h = firwin(numtaps, cutoff).
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
D = P["decimation"]


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"])


def generate(samples, rng):
    samples -= samples % D
    t = np.arange(samples)
    env = 0.5 * (1 + 0.8 * np.sin(2 * np.pi * t / 150) * np.sin(2 * np.pi * t / 1100))
    z = env * np.exp(1j * (2 * np.pi * 0.07 * t + 0.3 * np.sin(t / 40)))
    z = z + 0.02 * (rng.normal(size=samples) + 1j * rng.normal(size=samples))
    z = z * 0.99 / np.max(np.maximum(np.abs(z.real), np.abs(z.imag)))
    y = signal.lfilter(taps(), 1.0, np.abs(z))[D - 1::D]
    return dict(x=z, y=y, ready=(np.arange(len(y)) + 1) * D)
