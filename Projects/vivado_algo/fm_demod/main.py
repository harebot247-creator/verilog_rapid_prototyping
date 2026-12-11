"""FM discriminator with audio low-pass and decimation.

Instantaneous frequency (cycles per sample) from the phase difference of
successive complex samples, phase[-1] = 0:
    f[n] = wrap(angle(z[n]) - angle(z[n-1])) / (2 pi)
then y = (h * f)[m D + D - 1] with h = firwin(numtaps, cutoff).
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
D = P["decimation"]


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"])


def process(z):
    phase = np.angle(z)
    f = np.angle(np.exp(1j * np.diff(phase, prepend=0))) / (2 * np.pi)
    return signal.lfilter(taps(), 1.0, f)[D - 1::D]


def generate(samples, rng):
    samples -= samples % D
    t = np.arange(samples)
    message = 0.6 * np.sin(2 * np.pi * t / 97) + 0.3 * np.sin(2 * np.pi * t / 23.5)
    phase = 2 * np.pi * np.cumsum(0.02 + 0.15 * message)
    z = 0.8 * np.exp(1j * phase) + 0.03 * (rng.normal(size=samples) + 1j * rng.normal(size=samples))
    z = z * 0.99 / np.max(np.maximum(np.abs(z.real), np.abs(z.imag)))
    y = process(z)
    return dict(x=z, y=y, ready=(np.arange(len(y)) + 1) * D)
