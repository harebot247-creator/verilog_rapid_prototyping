"""CIC decimator followed by its droop-compensating FIR, decimate by R then 2.

1. CIC: N cascaded length-R moving averages, keep every R-th sample:
   c = (x * boxcar(R)^N / R^N)[m R]
2. Compensation: the CIC's passband droop at the decimated rate is
   H(f) = |sinc(f) / sinc(f / R)|^N (f in cycles per CIC output sample);
   h = firwin2(numtaps, f, 1/H(f) up to the passband edge, 0 beyond),
   y[k] = (h * c)[2k + 1].
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
R, NCIC = P["cic_rate"], P["cic_stages"]


def taps():
    f = np.linspace(0, 1, 513)                    # relative to Nyquist of the CIC output
    droop = np.abs(np.sinc(f / 2) / np.sinc(f / 2 / R)) ** NCIC
    gain = np.where(f <= P["passband"], 1 / droop, 0.0)
    gain[(f > P["passband"]) & (f < P["stopband"])] = 0.0
    return signal.firwin2(P["numtaps"], f, gain)


def process(x):
    for _ in range(NCIC):
        x = signal.lfilter(np.ones(R) / R, 1.0, x)
    return signal.lfilter(taps(), 1.0, x[::R])[1::2]


def generate(samples, rng):
    samples -= samples % (2 * R)
    t = np.arange(samples)
    x = sum(rng.uniform(0.05, 0.4) * np.cos(2 * np.pi * rng.uniform(0, 0.3 / R) * t + rng.uniform(0, 6.3)) for _ in range(4))
    x = x + 0.1 * np.cos(2 * np.pi * rng.uniform(0, 0.5) * t) + rng.normal(0, 0.02, samples)
    x = 0.95 * x / np.max(np.abs(x))
    y = process(x)
    return dict(x=x, y=y, ready=(np.arange(len(y)) + 1) * 2 * R)
