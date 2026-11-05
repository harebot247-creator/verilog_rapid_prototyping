"""Event counter.

Each input sample is one bit.  A count starts at zero and advances by
INCREMENT for every sample whose bit is 1; the output after every sample is the
current count.  The count wraps modulo 2**BITS, or, when FINAL is set, returns
to zero after reaching FINAL.
"""

import numpy as np

# params.yaml: bits, increment, final (or null)


def generate(samples, rng):
    x = (rng.random(samples) < 0.7).astype(np.int64)
    count, y = 0, []
    for bit in x:
        if bit:
            count = 0 if final is not None and count == final else (count + increment) % (1 << bits)
        y.append(count)
    return dict(x=x.astype(float), y=np.array(y, dtype=float), ready=np.arange(1, samples + 1))
