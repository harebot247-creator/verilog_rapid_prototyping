"""The same low-pass FIR applied independently to C channels.

Each input sample holds one value per channel; h = firwin(numtaps, cutoff)
filters every channel from rest: y[:, c] = lfilter(h, 1, x[:, c]).
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
C = P["channels"]


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"])


def generate(samples, rng):
    t = np.arange(samples)[:, None]
    x = sum(rng.uniform(0.05, 0.3, C) * np.cos(2 * np.pi * rng.uniform(0, 0.5, C) * t + rng.uniform(0, 6.3, C))
            for _ in range(4))
    x = x + rng.normal(0, 0.05, (samples, C))
    x = 0.95 * x / np.max(np.abs(x), axis=0)
    return dict(x=x, y=signal.lfilter(taps(), 1.0, x, axis=0), ready=np.arange(1, samples + 1))
