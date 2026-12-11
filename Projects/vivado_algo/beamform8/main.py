"""Narrow-band phased-array beamformer for a uniform linear array of K elements.

Element spacing is half a wavelength; steering to angle theta (degrees from
broadside) uses the weights w[k] = exp(-1j pi k sin(theta)) / K, and each
input sample (one complex value per element) becomes y = sum_k w[k] x[k].
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())
K = P["elements"]


def weights():
    return np.exp(-1j * np.pi * np.arange(K) * np.sin(np.radians(P["steer_degrees"]))) / K


def generate(samples, rng):
    t = np.arange(samples)[:, None]
    k = np.arange(K)[None, :]
    x = np.zeros((samples, K), complex)
    for angle, amp, f in [(P["steer_degrees"], 0.4, 0.01), (rng.uniform(-90, 90), 0.3, 0.07), (rng.uniform(-90, 90), 0.2, -0.13)]:
        x += amp * np.exp(2j * np.pi * f * t) * np.exp(1j * np.pi * k * np.sin(np.radians(angle)))
    x += 0.05 * (rng.normal(size=x.shape) + 1j * rng.normal(size=x.shape))
    x = x * 0.95 / np.max(np.maximum(np.abs(x.real), np.abs(x.imag)))
    return dict(x=x, y=x @ weights(), ready=np.arange(1, samples + 1))
