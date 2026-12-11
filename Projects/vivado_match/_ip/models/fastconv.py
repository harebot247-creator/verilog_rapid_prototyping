"""Block circular convolution through the frequency domain.

Each input sample is two complex 16-bit two's complement integers (x[n], h[n]);
the stream is cut into frames of N samples.  For every frame

    X = FFT(x),  H = FFT(h)                    (forward, scaled, see below)
    P[k] = floor((X[k] * H[k]) / 2**17)         (real and imaginary parts, each
                                                 of the exact complex product)
    y = IFFT(P)                                 (inverse, scaled)

and y (complex 16-bit, natural order) is the output frame: approximately the
circular convolution of x and h divided by 2**(17 + total shift - log2 N).

FFT(v), with shift schedule s_0, s_1, ... (one entry per stage), is a
radix-2^2 decimation-in-frequency transform in integers.  Stages t = 0..,
span L = N, N/4, ..., 4 (radix 4).  For every group and j < L/4, with
a_q = data[start + j + q*L/4]:
    u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3, u3 = a1 - a3, m = -j*u3
    (+j*u3 for the inverse);  y = (u0 + u1, u2 + m, u0 - u1, u2 - m)
y_q is multiplied by the twiddle W^(q*j*N/L) unless that exponent is 0 or
L == 4: with W^k = (C[k], S[k]), C[k] = floor(cos(2*pi*k/N) * 2**15 + 1/2),
S[k] = floor(-sin(2*pi*k/N) * 2**15 + 1/2) (negated for the inverse), each
exact product component p becomes (p + 511) >> (15 + s_t); an unmultiplied
y becomes y >> s_t (floor shifts).  The result is read out in base-4
digit-reversed index order, i.e. natural frequency order.
"""

import numpy as np

# params.yaml: N, forward_schedule, inverse_schedule, product_shift


def twiddles(n, inverse):
    k = np.arange(n)
    c = np.floor(np.cos(2 * np.pi * k / n) * 32768 + 0.5).astype(np.int64)
    s = np.floor(-np.sin(2 * np.pi * k / n) * 32768 + 0.5).astype(np.int64)
    return c, (-s if inverse else s)


def fft(re, im, sched, inverse):
    n = re.shape[1]
    F = re.shape[0]
    sg = -1 if inverse else 1
    wr_all, wi_all = twiddles(n, inverse)
    L = n
    for st in range(len(sched)):
        q = L // 4
        xr, xi = re.reshape(F, n // L, 4, q), im.reshape(F, n // L, 4, q)
        a = [(xr[:, :, t, :], xi[:, :, t, :]) for t in range(4)]
        u0 = (a[0][0] + a[2][0], a[0][1] + a[2][1])
        u2 = (a[0][0] - a[2][0], a[0][1] - a[2][1])
        u1 = (a[1][0] + a[3][0], a[1][1] + a[3][1])
        u3 = (a[1][0] - a[3][0], a[1][1] - a[3][1])
        m = (sg * u3[1], -sg * u3[0])
        yr = np.stack([u0[0] + u1[0], u2[0] + m[0], u0[0] - u1[0], u2[0] - m[0]], axis=2)
        yi = np.stack([u0[1] + u1[1], u2[1] + m[1], u0[1] - u1[1], u2[1] - m[1]], axis=2)
        s = sched[st]
        br, bi = yr >> s, yi >> s
        if L > 4:
            k = (np.arange(4)[:, None] * np.arange(q)[None, :]) * (n // L)
            wr, wi = wr_all[k % n][None, None], wi_all[k % n][None, None]
            pr, pi = yr * wr - yi * wi, yr * wi + yi * wr
            use = ((k % n) != 0)[None, None]
            br = np.where(use, (pr + 511) >> (15 + s), br)
            bi = np.where(use, (pi + 511) >> (15 + s), bi)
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
    xr, xi, hr, hi = (rng.integers(-32768, 32768, (frames, N), dtype=np.int64) for _ in range(4))
    xr[0], xi[0] = -32768, -32768                     # full-scale corner
    Xr, Xi = fft(xr, xi, forward_schedule, False)
    Hr, Hi = fft(hr, hi, forward_schedule, False)
    Pr = (Xr * Hr - Xi * Hi) >> product_shift
    Pi = (Xr * Hi + Xi * Hr) >> product_shift
    yr, yi = fft(Pr, Pi, inverse_schedule, True)
    x = np.column_stack([xr.ravel(), xi.ravel(), hr.ravel(), hi.ravel()]).astype(float)
    y = yr.ravel().astype(float) + 1j * yi.ravel().astype(float)
    return dict(x=x, y=y, ready=np.repeat((np.arange(frames) + 1) * N, N))
