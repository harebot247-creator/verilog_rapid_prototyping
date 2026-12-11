"""Schmidl-Cox timing / frequency-offset metric for a preamble of two equal halves.

For a complex stream x (zero before the first sample) and half length L:

    P[n] = (1/L) * sum_{k=0}^{L-1} x[n-k] * conj(x[n-k-L])

The output per input sample is (|P[n]|, angle(P[n])).  |P| peaks where the
two halves of the preamble line up; angle(P) there is -2*pi*L*cfo (cycles per
sample), the carrier-frequency-offset estimate.
"""

from pathlib import Path

import numpy as np
import yaml

P_ = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
L = P_["L"]


def metric(x):
    delayed = np.concatenate([np.zeros(L, complex), x[:-L]])
    p = np.convolve(x * np.conj(delayed), np.ones(L))[:len(x)] / L
    return np.column_stack([np.abs(p), np.angle(p)])


def test_signal(rng, n):
    """Back-to-back training sections, each a random QPSK half [A] repeated 4-10
    times, with a carrier offset and mild noise: the metric's operating region,
    where |P| is large and angle(P) is a meaningful frequency estimate."""
    parts, total = [], 0
    while total < n:
        half = (rng.choice([-1, 1], L) + 1j * rng.choice([-1, 1], L)) * 0.45
        section = np.tile(half, int(rng.integers(4, 11)))
        parts.append(section)
        total += len(section)
    x = np.concatenate(parts)[:n]
    x = x + rng.normal(0, 0.03, n) + 1j * rng.normal(0, 0.03, n)
    cfo = rng.uniform(-0.4, 0.4) / L
    x = x * np.exp(2j * np.pi * cfo * np.arange(n))
    return x * 0.95 / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))


def generate(samples, rng):
    x = test_signal(rng, samples)
    y = metric(x)
    # angle(P) is only defined where |P| is not small (section boundaries and
    # the start-up dip are measured separately)
    strong = y[:, 0] >= 0.25 * np.max(y[:, 0])
    groups = {"magnitude": np.column_stack([np.ones(samples, bool), np.zeros(samples, bool)]).ravel(),
              "angle": np.column_stack([np.zeros(samples, bool), strong]).ravel(),
              "angle_weak_signal": np.column_stack([np.zeros(samples, bool), ~strong]).ravel()}
    return dict(x=x, y=y, ready=np.arange(1, samples + 1), groups=groups, primary="magnitude")
