"""N-point FFT (or inverse FFT), unscaled, one frame of N samples at a time.

Inputs are complex IN_BITS two's complement fractions; integer codes X =
x * 2**(IN_BITS-1).  Outputs are the full-growth transform in the same scale
(OUT_BITS = IN_BITS + log2(N) + 1 bits), in natural order: for the forward
transform  Y[k] ~= sum_n X[n] exp(-2j*pi*n*k/N);  the inverse uses +j and no 1/N.

The arithmetic is exact except at the twiddle multiplications, so the result
is defined by the factorisation:

  radix-4 decimation in frequency (N = 4**s).  For every stage with span L
  (N, N/4, ..., 4) and every group, j = 0 .. L/4-1:
      a_q = data[start + j + q*L/4], q = 0..3
      y_0 = a0 + a1 + a2 + a3
      y_1 = a0 - j*a1 - a2 + j*a3          (the signs of j flip for inverse)
      y_2 = a0 - a1 + a2 - a3
      y_3 = a0 + j*a1 - a2 - j*a3
      data[start + j + q*L/4] = y_q * W^(q*j*N/L)   (no multiply when the
                                                    exponent is 0 or L == 4)
  output order: base-4 digit reversal of the index, undone to natural order.

  Twiddles W^k = exp(-2j*pi*k/N) are stored as round(cos * 2**15) and
  round(-sin * 2**15) (16-bit phase factors).  A twiddle product p (real or
  imaginary part of y * W, computed exactly) becomes (p + 255) >> 15: a
  truncation with a bias of 255/32768 of an output LSB.
"""

import math

import numpy as np

# params.yaml: N, architecture, inverse, scaled, schedule, in_bits, twiddle_bits, out_bits, rounding

TW = twiddle_bits
SHIFT = TW - 1
BIAS = 255


def twiddle(k):
    s = 1 << SHIFT
    c = math.floor(math.cos(2 * math.pi * k / N) * s + 0.5)
    si = math.floor(-math.sin(2 * math.pi * k / N) * s + 0.5)
    return c, (-si if inverse else si)


def digit_reverse(n, digits):
    r = 0
    for _ in range(digits):
        r, n = r * 4 + n % 4, n // 4
    return r


def transform(re, im):
    """re, im: (frames, N) integer arrays -> transformed (frames, N) arrays."""
    re, im = re.astype(object).copy(), im.astype(object).copy()
    s = -1 if inverse else 1
    L = N
    while L > 1:
        q4 = L // 4
        for start in range(0, N, L):
            for j in range(q4):
                idx = [start + j + q * q4 for q in range(4)]
                (a0r, a0i), (a1r, a1i), (a2r, a2i), (a3r, a3i) = [(re[:, i], im[:, i]) for i in idx]
                ys = [(a0r + a1r + a2r + a3r, a0i + a1i + a2i + a3i),
                      (a0r + s * a1i - a2r - s * a3i, a0i - s * a1r - a2i + s * a3r),
                      (a0r - a1r + a2r - a3r, a0i - a1i + a2i - a3i),
                      (a0r - s * a1i - a2r + s * a3i, a0i + s * a1r - a2i - s * a3r)]
                for q, (yr, yi) in enumerate(ys):
                    k = q * j * (N // L)
                    if k % N and L > 4:
                        wr, wi = twiddle(k)
                        yr, yi = (yr * wr - yi * wi + BIAS) >> SHIFT, (yr * wi + yi * wr + BIAS) >> SHIFT
                    re[:, idx[q]], im[:, idx[q]] = yr, yi
        L = q4
    order = [digit_reverse(i, round(math.log(N, 4))) for i in range(N)]
    return re[:, order], im[:, order]


def generate(samples, rng):
    frames = -(-samples // N)
    half = 1 << (in_bits - 1)
    re = rng.integers(-half, half, (frames, N), dtype=np.int64)
    im = rng.integers(-half, half, (frames, N), dtype=np.int64)
    re[0], im[0] = -half, -half                         # full-scale DC: largest growth
    yr, yi = transform(re, im)
    scale = float(half)
    x = (re + 1j * im).ravel() / scale
    y = (yr.astype(float) + 1j * yi.astype(float)).ravel() / scale
    return dict(x=x, y=y, ready=np.repeat((np.arange(frames) + 1) * N, N))
