"""Both real roots of a*t**2 + b*t + c = 0 per input sample (a, b, c).

r1 = (-b + sqrt(b**2 - 4ac)) / (2a),  r2 = (-b - sqrt(b**2 - 4ac)) / (2a).
Every input has distinct real roots in [-4, 4] (at least 0.25 apart: a double
root is ill-conditioned) and |a| in [0.5, 2].
"""

import numpy as np


def generate(samples, rng):
    roots = rng.uniform(-4, 4, (samples, 2))
    close = np.abs(roots[:, 0] - roots[:, 1]) < 0.25
    while close.any():
        roots[close, 1] = rng.uniform(-4, 4, close.sum())
        close = np.abs(roots[:, 0] - roots[:, 1]) < 0.25
    a = rng.uniform(0.5, 2, samples) * rng.choice([-1, 1], samples)
    b = -a * roots.sum(axis=1)
    c = a * roots.prod(axis=1)
    d = np.sqrt(b ** 2 - 4 * a * c)
    y = np.column_stack([(-b + d) / (2 * a), (-b - d) / (2 * a)])
    return dict(x=np.column_stack([a, b, c]), y=y, ready=np.arange(1, samples + 1))
