"""Magnitude and phase spectrum: an N-point FFT followed by a CORDIC vectoring stage.

Input: complex 16-bit two's complement integers, frames of N samples.  For
every frame the output is, per frequency bin k in natural order, the pair
(magnitude, phase) of X[k] = FFT(x)[k]:

1. FFT (radix-2^2 decimation in frequency, scaled, convergent rounding).
   Stages t = 0.. with span L = N, N/4, ..., 4.  For each group and
   j < L/4, with a_q = data[start + j + q*L/4]:
       u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3, u3 = a1 - a3, m = -j*u3
       y  = (u0 + u1, u2 + m, u0 - u1, u2 - m)
   y_q is multiplied by W^(q*j*N/L) unless the exponent is 0 or L == 4,
   W^k = (floor(cos(2*pi*k/N) * 2**15 + 1/2), floor(-sin(2*pi*k/N) * 2**15 + 1/2)).
   With s = SCHEDULE[t] and conv(v, s) = v / 2**s rounded half to even:
       multiplied:  conv((p + 511) >> 10, s + 5)   for each exact product component p
       otherwise:   conv(y, s), except the last stage with s == 3: conv(y >> 1, 2)
   Results are read in base-4 digit-reversed order (= natural frequency order).

2. CORDIC translate of (x, y) = (Re X[k], Im X[k]), read as fractions with 14
   fraction bits: magnitude in the same scale, phase in radians with 13
   fraction bits.  WI = 20 internal bits, data with 18 fraction bits, angles
   with 17; N_IT = 14 micro-rotations, atan(2**-i) and pi/2, pi constants
   rounded half up to 17 fraction bits except -pi/2, which is truncated:
       coarse step: by the quadrant of (x, y) (east: x - y >= 0, north: x + y >= 0)
         the vector is turned by 0, -pi/2, +pi/2 or pi (rot = 0, -NHALF, NHALF, FOLD,
         FOLD = HALF - NHALF), with (x, y) -> (x, y), (-y, x), (y, -x), (-x, -y)
       micro-rotation i = 1..N_IT: s = -1 if y >= 0 else +1,
         x, y, rot = x - s*(y >> i), y + s*(x >> i), rot + s*atan_i
       rot > FOLD wraps by -2*FOLD
       magnitude = floor(x * K / 2**22),  K = floor(prod_i (1 + 4**-i)**-1/2 * 2**18 + 1/2)
       phase     = floor(-rot / 2**4)
"""

import math

import numpy as np

# params.yaml: N, schedule

# ---------------------------------------------------------------- FFT


def conv(v, s):
    if s == 0:
        return v
    q = v >> s
    r = v - (q << s)
    h = 1 << (s - 1)
    return q + ((r > h) | ((r == h) & ((q & 1) == 1)))


def fft(re, im):
    n = re.shape[1]
    F = re.shape[0]
    k_all = np.arange(n)
    wr_all = np.floor(np.cos(2 * np.pi * k_all / n) * 32768 + 0.5).astype(np.int64)
    wi_all = np.floor(-np.sin(2 * np.pi * k_all / n) * 32768 + 0.5).astype(np.int64)
    L, stages = n, len(schedule)
    for st in range(stages):
        q = L // 4
        xr, xi = re.reshape(F, n // L, 4, q), im.reshape(F, n // L, 4, q)
        a = [(xr[:, :, t, :], xi[:, :, t, :]) for t in range(4)]
        u0 = (a[0][0] + a[2][0], a[0][1] + a[2][1])
        u2 = (a[0][0] - a[2][0], a[0][1] - a[2][1])
        u1 = (a[1][0] + a[3][0], a[1][1] + a[3][1])
        u3 = (a[1][0] - a[3][0], a[1][1] - a[3][1])
        m = (u3[1], -u3[0])
        yr = np.stack([u0[0] + u1[0], u2[0] + m[0], u0[0] - u1[0], u2[0] - m[0]], axis=2)
        yi = np.stack([u0[1] + u1[1], u2[1] + m[1], u0[1] - u1[1], u2[1] - m[1]], axis=2)
        s = schedule[st]
        if s == 3 and st == stages - 1:
            br, bi = conv(yr >> 1, 2), conv(yi >> 1, 2)
        else:
            br, bi = conv(yr, s), conv(yi, s)
        if L > 4:
            k = (np.arange(4)[:, None] * np.arange(q)[None, :]) * (n // L)
            wr, wi = wr_all[k % n][None, None], wi_all[k % n][None, None]
            pr, pi = yr * wr - yi * wi, yr * wi + yi * wr
            use = ((k % n) != 0)[None, None]
            br = np.where(use, conv((pr + 511) >> 10, s + 5), br)
            bi = np.where(use, conv((pi + 511) >> 10, s + 5), bi)
        re, im = br.reshape(F, n), bi.reshape(F, n)
        L = q
    pos = np.zeros(n, np.int64)
    rem, span = np.arange(n), n
    while span > 1:
        span //= 4
        pos += (rem % 4) * span
        rem //= 4
    return re[:, pos], im[:, pos]


# ---------------------------------------------------------------- CORDIC
OUT_BITS = 16
N_IT = OUT_BITS - 2
WI = OUT_BITS + math.ceil(math.log2(N_IT))          # 20
FZ = WI - 3                                        # angle fraction bits
SHIFT = WI - OUT_BITS


def enc(angle):
    return math.floor(angle * 2 ** FZ + 0.5)


HALF = enc(math.pi / 2)
NHALF = math.floor(-math.pi / 2 * 2 ** FZ)
FOLD = HALF - NHALF
ATAN = [enc(math.atan(2.0 ** -i)) for i in range(1, N_IT + 1)]
GAIN = math.prod((1 + 2.0 ** (-2 * i)) ** -0.5 for i in range(1, N_IT + 1))
SCALE_BITS = OUT_BITS + 2
SCALE = math.floor(GAIN * 2 ** SCALE_BITS + 0.5)


def translate(x, y):
    x, y = x << (WI - OUT_BITS), y << (WI - OUT_BITS)
    east, north = (x - y >= 0), (x + y >= 0)
    rot = np.select([east & north, east & ~north, ~east & north], [0, -NHALF, NHALF], FOLD)
    x, y = (np.select([east & north, east & ~north, ~east & north], [x, -y, y], -x),
            np.select([east & north, east & ~north, ~east & north], [y, x, -x], -y))
    for i, a in zip(range(1, N_IT + 1), ATAN):
        s = np.where(y >= 0, -1, 1)
        x, y, rot = x - s * (y >> i), y + s * (x >> i), rot + s * a
    rot = np.where(rot > FOLD, rot - 2 * FOLD, rot)
    return (x * SCALE) >> (SCALE_BITS + SHIFT), (-rot) >> SHIFT


def generate(samples, rng):
    frames = -(-samples // N)
    re = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    im = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    re[0], im[0] = -32768, -32768                     # full-scale corner
    t = np.arange(N)
    for f in range(1, frames, 2):                     # strong tones: large magnitudes in some bins
        k = int(rng.integers(0, N))
        re[f] = np.round(30000 * np.cos(2 * np.pi * k * t / N)).astype(np.int64)
        im[f] = np.round(30000 * np.sin(2 * np.pi * k * t / N)).astype(np.int64)
    Xr, Xi = fft(re, im)
    mag, ph = translate(Xr.ravel(), Xi.ravel())
    x = re.ravel().astype(float) + 1j * im.ravel().astype(float)
    return dict(x=x, y=np.column_stack([mag, ph]).astype(float), ready=np.repeat((np.arange(frames) + 1) * N, N))
