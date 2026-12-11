"""Digital up-converter: complex baseband to a real IF stream.

1. Interpolate by 2: zero-stuff and filter with h = 2 * firwin(numtaps, cutoff)
2. CIC interpolation by R: zero-stuff by R, N cascaded length-R moving sums,
   divided by R**(N-1) (unity gain)
3. Shift to f0 and take the real part: y[n] = Re(u[n] exp(2j pi f0 n))
Each input sample produces 2R output samples.
"""

from pathlib import Path

import numpy as np
import yaml
from scipy import signal

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
F0, R, NCIC = P["f0"], P["cic_rate"], P["cic_stages"]


def taps():
    return 2 * signal.firwin(P["numtaps"], P["cutoff"])


def upsample(x, k):
    u = np.zeros(len(x) * k, complex)
    u[::k] = x
    return u


def process(x):
    a = signal.lfilter(taps(), 1.0, upsample(x, 2))
    u = upsample(a, R)
    for _ in range(NCIC):
        u = signal.lfilter(np.ones(R), 1.0, u)
    u = u / R ** (NCIC - 1)
    return np.real(u * np.exp(2j * np.pi * F0 * np.arange(len(u))))


def generate(samples, rng):
    n = max(1, samples // (2 * R))
    t = np.arange(n)
    x = 0.4 * np.exp(2j * np.pi * 0.03 * t) + 0.3 * (rng.normal(size=n) + 1j * rng.normal(size=n)) / 2
    x = 0.95 * x / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))
    return dict(x=x, y=process(x), ready=np.repeat(np.arange(1, n + 1), 2 * R))
