"""Fixed delay line.

The output stream is the input stream delayed by DEPTH - 1 samples: output n
is input n - (DEPTH - 1), and zero before the line has filled.
"""

import numpy as np

# params.yaml: width, depth


def generate(samples, rng):
    x = rng.integers(-(1 << (width - 1)), 1 << (width - 1), samples, dtype=np.int64)
    lag = depth - 1
    y = np.concatenate([np.zeros(lag, dtype=np.int64), x])[:samples]
    return dict(x=x.astype(float), y=y.astype(float), ready=np.arange(1, samples + 1))
