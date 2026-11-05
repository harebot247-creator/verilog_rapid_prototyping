"""CIC (cascaded integrator-comb) decimator or interpolator, full precision.

N = STAGES integrators and N combs with differential delay M = DELAY around a
rate change by R = RATE.  Its impulse response is the length R*M boxcar
convolved with itself N times, h = boxcar(R*M)^*N, so with integer input
codes X[n] (DATA_BITS two's complement):

  decimation:     acc[n] = sum_k h[k] X[n-k];  output m is acc[m*R]
  interpolation:  the input is zero-stuffed by R and filtered by h

The output is exact (OUT_BITS wide), in the same fractional scale as the input.
"""

import numpy as np

# params.yaml: kind, rate, stages, delay, data_bits, out_bits


def response():
    h = np.array([1], dtype=object)
    for _ in range(stages):
        h = np.convolve(h, np.ones(rate * delay, dtype=object))
    return h


def generate(samples, rng):
    bits = data_bits
    samples -= samples % rate
    X = rng.integers(-(1 << (bits - 1)), 1 << (bits - 1), samples, dtype=np.int64).astype(object)
    X[:64] = -(1 << (bits - 1))                              # full-scale step: worst-case growth
    h = response()
    if kind == "interpolation":
        up = np.zeros(samples * rate, dtype=object)
        up[::rate] = X
        X_in = up
    else:
        X_in = X
    acc = np.convolve(X_in, h)[:len(X_in)]
    if kind == "decimation":
        y = acc[::rate]
        ready = np.arange(len(y)) * rate + 1
    else:
        y = acc
        ready = np.arange(len(y)) // rate + 1
    return dict(x=X.astype(float) / 2.0 ** (bits - 1), y=y.astype(float) / 2.0 ** (bits - 1), ready=ready)
