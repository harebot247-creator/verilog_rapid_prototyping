"""FIR filter designed with scipy: firwin(numtaps, cutoff, pass_zero) applied from rest.

cutoff is relative to Nyquist (1.0); one cutoff with pass_zero true is a
low-pass, two cutoffs with pass_zero false a band-pass.  y = lfilter(h, 1, x).
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"], pass_zero=P["pass_zero"], window=P.get("window", "hamming"))


def test_signal(rng, n):
    t = np.arange(n)
    x = sum(rng.uniform(0.05, 0.4) * np.cos(2 * np.pi * rng.uniform(0, 0.5) * t + rng.uniform(0, 6.3)) for _ in range(6))
    x = x + rng.normal(0, 0.05, n)
    return 0.95 * x / np.max(np.abs(x))


def generate(samples, rng):
    x = test_signal(rng, samples)
    return dict(x=x, y=signal.lfilter(taps(), 1.0, x), ready=np.arange(1, samples + 1))
