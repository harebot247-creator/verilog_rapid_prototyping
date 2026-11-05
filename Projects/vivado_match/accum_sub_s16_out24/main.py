"""Running accumulator.

The output after each input sample is the running sum (mode add) or running
negated sum (mode subtract) of every sample so far, starting from zero, kept
in OUT_BITS bits: it wraps around modulo 2**OUT_BITS like a hardware
register, read as two's complement when SIGNED.
"""

import numpy as np

# params.yaml: in_bits, out_bits, signed, mode (add | subtract)


def generate(samples, rng):
    low, high = (-(1 << (in_bits - 1)), 1 << (in_bits - 1)) if signed else (0, 1 << in_bits)
    x = rng.integers(low, high, samples, dtype=np.int64).astype(object)
    total = np.cumsum(x if mode == "add" else -x) % (1 << out_bits)
    if signed:
        total = np.where(total >= (1 << (out_bits - 1)), total - (1 << out_bits), total)
    return dict(x=np.asarray(x, dtype=float), y=np.asarray(total, dtype=float), ready=np.arange(1, samples + 1))
