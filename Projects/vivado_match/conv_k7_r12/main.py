"""Convolutional encoder (constraint length K, one generator per output bit).

The encoder shift register starts at zero.  For every input bit u[n] it emits
one bit per generator g:  out_g[n] = parity(g & state), where state is the
K-bit word (u[n] << (K-1)) | (u[n-1] << (K-2)) | ... | u[n-K+1], i.e. the
generator's most significant bit taps the newest input bit.
"""

import numpy as np

# params.yaml: constraint_length, polynomials


def generate(samples, rng):
    k = constraint_length
    u = rng.integers(0, 2, samples)
    state, y = 0, []
    for bit in u:
        state = (state >> 1) | (int(bit) << (k - 1))
        y.append([bin(state & g).count("1") & 1 for g in polynomials])
    return dict(x=u.astype(float), y=np.array(y, dtype=float), ready=np.arange(1, samples + 1))
