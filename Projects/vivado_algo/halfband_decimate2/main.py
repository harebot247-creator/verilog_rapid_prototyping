"""Half-band low-pass filter, decimate by 2.

h = remez(numtaps, [0, 0.25 - tw, 0.25 + tw, 0.5], [1, 0]) (sample rate 1);
every other tap of a half-band design is (ideally) zero, which is forced
here.  y[m] = (h * x)[2m + 1].
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def taps():
    n = P["numtaps"]
    h = signal.remez(n, [0, 0.25 - P["transition"], 0.25 + P["transition"], 0.5], [1, 0])
    k = np.arange(n) - (n - 1) // 2
    h[(k != 0) & (k % 2 == 0)] = 0
    h[(n - 1) // 2] = 0.5
    return h


def generate(samples, rng):
    samples -= samples % 2
    t = np.arange(samples)
    x = sum(rng.uniform(0.05, 0.4) * np.cos(2 * np.pi * rng.uniform(0, 0.5) * t + rng.uniform(0, 6.3)) for _ in range(5))
    x = 0.95 * x / np.max(np.abs(x))
    y = signal.lfilter(taps(), 1.0, x)[1::2]
    return dict(x=x, y=y, ready=np.arange(1, len(y) + 1) * 2)
