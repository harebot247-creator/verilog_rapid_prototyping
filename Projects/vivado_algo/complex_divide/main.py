"""Complex division per input sample (a, b): y = a / b."""

import numpy as np


def generate(samples, rng):
    b = rng.uniform(0.25, 1, samples) * np.exp(1j * rng.uniform(-np.pi, np.pi, samples))
    q = rng.uniform(0, 3.9, samples) * np.exp(1j * rng.uniform(-np.pi, np.pi, samples))
    a = q * b
    a = np.where(np.maximum(np.abs(a.real), np.abs(a.imag)) < 0.999, a, a * 0.999 / np.maximum(np.abs(a.real), np.abs(a.imag)))
    return dict(x=np.column_stack([a, b]), y=a / b, ready=np.arange(1, samples + 1))
