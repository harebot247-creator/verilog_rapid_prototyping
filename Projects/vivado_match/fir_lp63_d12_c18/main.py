"""FIR filter with integer coefficients (single rate, decimating or interpolating).

Input samples are DATA_BITS two's complement fractions x[n] (integer codes
X[n] = x[n] * 2**(bits-1)).  With integer coefficients h[k] the exact result
is the integer convolution  acc[n] = sum_k h[k] * X[n-k]  (X is zero before
the stream starts).

  decimation D:     output m is acc[m*D + DECIMATION_PHASE]
  interpolation L:  the input is zero-stuffed (L-1 zeros after each sample)
                    and filtered, giving L outputs per input
  CHANNELS > 1:     the input interleaves that many independent channels,
                    each filtered on its own; the output interleaves alike

The exact result has FULL_BITS bits.  When OUT_BITS is smaller the output is
its most significant OUT_BITS bits, with the dropped bits handled by ROUNDING:
truncate_lsbs (toward minus infinity), symmetric_rounding_to_infinity (half
away from zero) or convergent_rounding_to_even (half to even).
"""

import numpy as np

# params.yaml: coefficients, coef_bits, data_bits, decimation, decimation_phase,
#              interpolation, rounding, full_bits, out_bits, channels


def requantize(acc, drop):
    if drop <= 0:
        return acc
    out = []
    for v in acc:
        q, r = v >> drop, v & ((1 << drop) - 1)
        half = 1 << (drop - 1)
        if rounding == "symmetric_rounding_to_infinity":
            q += 1 if (r > half or (r == half and v >= 0)) else 0
        elif rounding == "convergent_rounding_to_even":
            q += 1 if (r > half or (r == half and q & 1)) else 0
        out.append(q)
    return np.array(out, dtype=object)


def filter_one(X):
    h = np.array(coefficients, dtype=object)
    if interpolation > 1:
        up = np.zeros(len(X) * interpolation, dtype=object)
        up[::interpolation] = X
        X = up
    acc = np.array([sum(h[k] * X[n - k] for k in range(len(h)) if n - k >= 0) for n in range(len(X))],
                   dtype=object)
    if decimation > 1:
        acc = acc[decimation_phase::decimation]
    return acc


def generate(samples, rng):
    bits = data_bits
    samples -= samples % (channels * decimation)
    X = rng.integers(-(1 << (bits - 1)), 1 << (bits - 1), samples, dtype=np.int64).astype(object)
    X[:8] = [-(1 << (bits - 1))] * 4 + [(1 << (bits - 1)) - 1] * 4     # worst case growth
    lanes = [filter_one(X[c::channels]) for c in range(channels)]
    acc = np.column_stack(lanes).ravel() if channels > 1 else lanes[0]
    y = requantize(acc, full_bits - out_bits)
    if decimation > 1:
        ready = np.arange(len(y)) * decimation + decimation_phase + 1
    elif interpolation > 1:
        ready = np.arange(len(y)) // interpolation + 1
    else:
        ready = np.arange(1, len(y) + 1)
    out_frac = (bits - 1) + (coef_bits - 1) - (full_bits - out_bits)
    return dict(x=X.astype(float) / 2.0 ** (bits - 1), y=y.astype(float) / 2.0 ** out_frac, ready=ready)
