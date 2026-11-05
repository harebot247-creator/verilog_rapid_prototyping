"""Sine/cosine lookup (direct digital synthesis).

Each input sample is a phase p in [0, 1) cycles with PHASE_BITS bits
(integer code P = p * 2**PHASE_BITS).  With ACCUMULATE set, the input is
instead a phase increment and the phase is the running sum of increments
modulo 1 cycle.  The output is (cos, sin) of 2*pi*p (just sin when OUTPUTS
is [sin]), each an OUT_BITS two's complement fraction:

    round(sin(2*pi*p) * (2**(OUT_BITS-1) - 2)) / 2**(OUT_BITS-1)

(the amplitude is two codes below full scale).  The core's pipeline only
advances on new input, so a few unmeasured samples follow the stream to push
the last measured results out.
"""

import numpy as np

# params.yaml: phase_bits, out_bits, outputs, noise_shaping, accumulate, amplitude


def table(P):
    angle = 2 * np.pi * P / 2.0 ** phase_bits
    amp = 2 ** (out_bits - 1) - 2
    return {"sin": np.round(np.sin(angle) * amp), "cos": np.round(np.cos(angle) * amp)}


FLUSH = 16


def generate(samples, rng):
    measured, samples = samples, samples + FLUSH
    P = rng.integers(0, 1 << phase_bits, samples)
    P[:min(samples, 1 << phase_bits)] = np.arange(min(samples, 1 << phase_bits))
    if accumulate:
        inc = rng.integers(0, 1 << phase_bits, samples)
        phase = np.cumsum(inc) % (1 << phase_bits)
        x = inc
    else:
        phase, x = P, P
    values = table(phase)
    y = np.column_stack([values[name] for name in outputs])
    return dict(x=x / 2.0 ** phase_bits, y=y[:measured] / 2.0 ** (out_bits - 1), ready=np.arange(1, measured + 1))
