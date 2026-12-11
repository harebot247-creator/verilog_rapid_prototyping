"""Digital down-converter for a real ADC stream.

1. Mix to baseband: z[n] = x[n] * exp(-2j pi f0 n)   (f0 in cycles per sample)
2. CIC decimation by R: N cascaded length-R moving averages, keep every R-th
   sample (z * boxcar(R)^N / R^N)[m R]
3. Channel filter and decimate by 2: h = firwin(numtaps, cutoff),
   y[k] = (h * c)[2k + 1]
The output is the complex baseband stream at 1 / (2R) of the input rate.
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
F0, R, NCIC = P["f0"], P["cic_rate"], P["cic_stages"]


def taps():
    return signal.firwin(P["numtaps"], P["cutoff"])


def cic_decimate(z):
    for _ in range(NCIC):
        z = signal.lfilter(np.ones(R) / R, 1.0, z)
    return z[::R]


def process(x):
    z = x * np.exp(-2j * np.pi * F0 * np.arange(len(x)))
    c = cic_decimate(z)
    return signal.lfilter(taps(), 1.0, c)[1::2]


def generate(samples, rng):
    samples -= samples % (2 * R)
    t = np.arange(samples)
    x = sum(a * np.cos(2 * np.pi * (F0 + df) * t + rng.uniform(0, 6.3))
            for a, df in [(rng.uniform(0.1, 0.4), rng.uniform(-0.4, 0.4) / (2 * R)) for _ in range(3)])
    x = x + 0.2 * np.cos(2 * np.pi * rng.uniform(0, 0.5) * t) + rng.normal(0, 0.02, samples)   # out-of-band
    x = 0.95 * x / np.max(np.abs(x))
    y = process(x)
    return dict(x=x, y=y, ready=(np.arange(len(y)) + 1) * 2 * R)
