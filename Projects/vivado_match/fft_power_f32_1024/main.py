"""Power spectrum in single-precision floating point.

Input: complex 16-bit two's complement integers, frames of N samples.  For
every frame and bin k (natural order) the output is the IEEE-754 binary32 bit
pattern (as an unsigned 32-bit integer) of

    P[k] = fl( fl(r*r) + fl(i*i) ),   r = Re X[k] / 2**15,  i = Im X[k] / 2**15

where fl() rounds to nearest, ties to even (r and i are exact in binary32),
and X = FFT(x) computed in integers as follows (radix-2^2 decimation in
frequency, scaled by SCHEDULE, convergent rounding):
  stages t with span L = N, N/4, ..., 4; for each group and j < L/4 with
  a_q = data[start + j + q*L/4]: u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3,
  u3 = a1 - a3, m = -j*u3, y = (u0 + u1, u2 + m, u0 - u1, u2 - m);
  y_q is multiplied by W^(q*j*N/L) unless the exponent is 0 or L == 4,
  W^k = (floor(cos(2*pi*k/N) * 2**15 + 1/2), floor(-sin(2*pi*k/N) * 2**15 + 1/2));
  with s = SCHEDULE[t] and conv(v, s) = v / 2**s rounded half to even:
  each exact product component p -> conv((p + 511) >> 10, s + 5), an
  unmultiplied y -> conv(y, s) (last stage with s == 3: conv(y >> 1, 2));
  results in base-4 digit-reversed order (natural frequency order).
"""

import numpy as np

# params.yaml: N, schedule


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


def generate(samples, rng):
    frames = -(-samples // N)
    re = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    im = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    re[0], im[0] = -32768, -32768
    t = np.arange(N)
    for f in range(1, frames, 2):                       # tones plus a weak noise floor
        k = int(rng.integers(0, N))
        re[f] = np.round(20000 * np.cos(2 * np.pi * k * t / N)).astype(np.int64) + rng.integers(-64, 64, N)
        im[f] = np.round(20000 * np.sin(2 * np.pi * k * t / N)).astype(np.int64) + rng.integers(-64, 64, N)
    Xr, Xi = fft(re, im)
    r = (Xr.ravel() / 32768.0).astype(np.float32)
    i = (Xi.ravel() / 32768.0).astype(np.float32)
    p = (r * r) + (i * i)                               # binary32 arithmetic, RNE
    bits = p.astype(np.float32).view(np.uint32).astype(np.float64)
    x = re.ravel().astype(float) + 1j * im.ravel().astype(float)
    return dict(x=x, y=bits, ready=np.repeat((np.arange(frames) + 1) * N, N))
