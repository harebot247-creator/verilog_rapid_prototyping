"""Digital down-converter followed by a spectrum: real samples in, complex
256-bin spectra of the decimated baseband out.

Input: real 16-bit two's complement samples x[n].  Per input sample:

1. Oscillator: phase p_n = ((n + OSC_OFFSET) * PINC) mod 2**PHASE_BITS
   c_n = round(cos(2*pi*p_n / 2**PHASE_BITS) * A),
   s_n = round(sin(2*pi*p_n / 2**PHASE_BITS) * A),   A = 2**15 - 2
   (round half to even).  PINC is the two's complement of the tuning word,
   so (c_n, s_n) = exp(-j*2*pi*n*f0) for f0 = (2**PHASE_BITS - PINC) / 2**PHASE_BITS.
2. Mixer: I_n = floor(x_n * c_n / 2**15),  Q_n = floor(x_n * s_n / 2**15).
3. CIC decimator on I and on Q: STAGES integrators and combs, rate R = CIC_RATE,
   differential delay 1, full precision: acc = (h * v)[n] with
   h = boxcar(R) convolved with itself STAGES times; output m is acc[m*R].
4. FIR decimate-by-2 on both: acc2 = sum_k h_k * u[n-k] (u zero before the
   start), output m is acc2[2m + 1], reduced to 16 bits by dropping
   FIR_DROP bits with round-half-to-even.
5. FFT of each 256 consecutive decimated complex samples (I + jQ): radix-2^2
   decimation in frequency, scaled by SCHEDULE, convergent rounding:
   stages t with span L = 256, 64, 16, 4; for each group and j < L/4 with
   a_q = data[start + j + q*L/4]: u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3,
   u3 = a1 - a3, m = -j*u3, y = (u0 + u1, u2 + m, u0 - u1, u2 - m);
   y_q is multiplied by W^(q*j*256/L) unless the exponent is 0 or L == 4,
   W^k = (floor(cos(2*pi*k/256) * 2**15 + 1/2), floor(-sin(2*pi*k/256) * 2**15 + 1/2)),
   each exact product component p -> conv((p + 511) >> 10, s + 5); otherwise
   conv(y, s), the last stage with s == 3 using conv(y >> 1, 2); conv(v, s) is
   v / 2**s rounded half to even.  Output in natural frequency order.
"""

import numpy as np

# params.yaml: phase_bits, pinc, osc_offset, cic_rate, cic_stages, fir_coefficients, fir_drop, schedule, N

A = 2 ** 15 - 2


def conv(v, s):
    if np.ndim(s) == 0 and s == 0:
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


def downconvert(x):
    n = np.arange(len(x), dtype=np.int64)
    p = ((n + osc_offset) * pinc) % (1 << phase_bits)
    ang = 2 * np.pi * p / 2.0 ** phase_bits
    c = np.round(np.cos(ang) * A).astype(np.int64)
    s = np.round(np.sin(ang) * A).astype(np.int64)
    return (x * c) >> 15, (x * s) >> 15


def cic(v):
    h = np.array([1], dtype=np.int64)
    for _ in range(cic_stages):
        h = np.convolve(h, np.ones(cic_rate, dtype=np.int64))
    return np.convolve(v, h)[:len(v)][::cic_rate]


def fir(u):
    acc = np.convolve(u.astype(object), np.array(fir_coefficients, dtype=object))[:len(u)]
    acc = np.array([int(v) for v in acc[1::2]], dtype=object)
    q = np.array([int(v) >> fir_drop for v in acc], dtype=np.int64)
    r = np.array([int(v) - (int(v) >> fir_drop << fir_drop) for v in acc], dtype=np.int64)
    h = 1 << (fir_drop - 1)
    return q + ((r > h) | ((r == h) & ((q & 1) == 1)))


def generate(samples, rng):
    per = N * cic_rate * 2
    frames = max(2, -(-samples // per))
    total = frames * per
    t = np.arange(total)
    tones = 9000 * np.cos(2 * np.pi * 0.071 * t) + 7000 * np.cos(2 * np.pi * 0.0617 * t + 1.0)
    x = np.clip(np.round(tones + rng.normal(0, 3000, total)), -32768, 32767).astype(np.int64)
    x[:64] = -32768                                                 # full-scale corner
    I, Q = downconvert(x)
    I, Q = fir(cic(I)), fir(cic(Q))
    yr, yi = fft(I.reshape(frames, N), Q.reshape(frames, N))
    y = yr.ravel().astype(float) + 1j * yi.ravel().astype(float)
    return dict(x=x.astype(float), y=y, ready=np.repeat((np.arange(frames) + 1) * per, N))
