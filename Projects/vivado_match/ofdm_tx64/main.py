"""OFDM-style transmitter: subcarrier symbols in, complex up-converted IF samples out.

Input: complex 16-bit two's complement subcarrier values, frames of N = 64
(one OFDM symbol, natural frequency order).  Per symbol:

1. Inverse FFT, scaled: radix-2^2 decimation in frequency in integers.
   Stages t with span L = 64, 16, 4; for each group and j < L/4, with
   a_q = data[start + j + q*L/4]:
       u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3, u3 = a1 - a3, m = +j*u3
       y = (u0 + u1, u2 + m, u0 - u1, u2 - m)
   y_q is multiplied by W^(q*j*64/L) unless the exponent is 0 or L == 4,
   W^k = (floor(cos(2*pi*k/64) * 2**15 + 1/2), -floor(-sin(2*pi*k/64) * 2**15 + 1/2));
   each exact product component p becomes (p + 511) >> (15 + s), otherwise
   y >> s, with s = SCHEDULE[t].  Read out in natural time order.
2. Cyclic prefix: the symbol's last CP samples, then all N samples.
3. FIR interpolate by 2 on I and Q: zero-stuff (one zero after each sample),
   convolve with FIR_COEFFICIENTS (exact), drop FIR_DROP bits with
   round-half-to-even -> 16 bits.
4. CIC interpolate by CIC_RATE on I and Q: zero-stuff (CIC_RATE - 1 zeros after
   each sample), convolve with boxcar(CIC_RATE) convolved with itself
   CIC_STAGES times (exact).
5. Mixer: oscillator phase p_n = ((n + OSC_OFFSET) * PINC) mod 2**PHASE_BITS for
   output sample n, c_n = round(cos(2*pi*p_n/2**PHASE_BITS) * (2**15 - 2)),
   s_n likewise with sin (round half to even);  out = floor((I + jQ)(c + js) / 2**MIX_DROP)
   per real and imaginary part of the exact product.
The streams are continuous across symbols (filters keep their history).
"""

import numpy as np

# params.yaml: N, cp, schedule, fir_coefficients, fir_drop, cic_rate, cic_stages,
#              phase_bits, pinc, osc_offset, mix_drop


def ifft(re, im):
    n = re.shape[1]
    F = re.shape[0]
    k = np.arange(n)
    wr_all = np.floor(np.cos(2 * np.pi * k / n) * 32768 + 0.5).astype(np.int64)
    wi_all = -np.floor(-np.sin(2 * np.pi * k / n) * 32768 + 0.5).astype(np.int64)
    L = n
    for st, s in enumerate(schedule):
        q = L // 4
        xr, xi = re.reshape(F, n // L, 4, q), im.reshape(F, n // L, 4, q)
        a = [(xr[:, :, t, :], xi[:, :, t, :]) for t in range(4)]
        u0 = (a[0][0] + a[2][0], a[0][1] + a[2][1])
        u2 = (a[0][0] - a[2][0], a[0][1] - a[2][1])
        u1 = (a[1][0] + a[3][0], a[1][1] + a[3][1])
        u3 = (a[1][0] - a[3][0], a[1][1] - a[3][1])
        m = (-u3[1], u3[0])
        yr = np.stack([u0[0] + u1[0], u2[0] + m[0], u0[0] - u1[0], u2[0] - m[0]], axis=2)
        yi = np.stack([u0[1] + u1[1], u2[1] + m[1], u0[1] - u1[1], u2[1] - m[1]], axis=2)
        br, bi = yr >> s, yi >> s
        if L > 4:
            kk = (np.arange(4)[:, None] * np.arange(q)[None, :]) * (n // L)
            wr, wi = wr_all[kk % n][None, None], wi_all[kk % n][None, None]
            pr, pi = yr * wr - yi * wi, yr * wi + yi * wr
            use = ((kk % n) != 0)[None, None]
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


def conv_round(v, s):
    q = v >> s
    r = v - (q << s)
    h = 1 << (s - 1)
    return q + ((r > h) | ((r == h) & ((q & 1) == 1)))


def interpolate(v, taps, rate):
    up = np.zeros(len(v) * rate, dtype=np.int64)
    up[::rate] = v
    return np.convolve(up, np.asarray(taps, dtype=np.int64))[:len(up)]


def generate(samples, rng):
    frames = max(4, -(-samples // N))
    re = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    im = rng.integers(-32768, 32768, (frames, N), dtype=np.int64)
    qpsk = rng.random(frames) < 0.5                       # some symbols as QPSK-like constellations
    re[qpsk] = np.where(rng.random((qpsk.sum(), N)) < 0.5, -23000, 23000)
    im[qpsk] = np.where(rng.random((qpsk.sum(), N)) < 0.5, -23000, 23000)
    yr, yi = ifft(re, im)
    yr = np.concatenate([yr[:, N - cp:], yr], axis=1).ravel()
    yi = np.concatenate([yi[:, N - cp:], yi], axis=1).ravel()
    I = conv_round(interpolate(yr, fir_coefficients, 2), fir_drop)
    Q = conv_round(interpolate(yi, fir_coefficients, 2), fir_drop)
    h = np.array([1], dtype=np.int64)
    for _ in range(cic_stages):
        h = np.convolve(h, np.ones(cic_rate, dtype=np.int64))
    I, Q = interpolate(I, h, cic_rate), interpolate(Q, h, cic_rate)
    n = np.arange(len(I), dtype=np.int64)
    p = ((n + osc_offset) * pinc) % (1 << phase_bits)
    ang = 2 * np.pi * p / 2.0 ** phase_bits
    c = np.round(np.cos(ang) * (2 ** 15 - 2)).astype(np.int64)
    s = np.round(np.sin(ang) * (2 ** 15 - 2)).astype(np.int64)
    out_r, out_i = (I * c - Q * s) >> mix_drop, (I * s + Q * c) >> mix_drop
    per = (N + cp) * 2 * cic_rate
    x = re.ravel().astype(float) + 1j * im.ravel().astype(float)
    y = out_r.astype(float) + 1j * out_i.astype(float)
    return dict(x=x, y=y, ready=np.repeat((np.arange(frames) + 1) * N, per))
