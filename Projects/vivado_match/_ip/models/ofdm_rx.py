"""OFDM-style receiver: complex IF samples in, per-subcarrier magnitude and phase out.

Input: complex 16-bit two's complement IF samples z[n] (8x oversampled).  Steps:

1. Mixer: oscillator phase p_n = ((n + OSC_OFFSET) * PINC) mod 2**PHASE_BITS,
   c_n = round(cos(2*pi*p_n/2**PHASE_BITS) * (2**15 - 2)), s_n likewise with sin
   (round half to even); (I, Q) = floor((z_n * (c_n + j s_n)) / 2**15) per part
   of the exact complex product.
2. CIC decimate by CIC_RATE on I and Q: STAGES integrators/combs, delay 1, full
   precision; acc = (h * v)[n], h = boxcar(CIC_RATE) convolved STAGES times;
   output m is acc[m * CIC_RATE].
3. FIR decimate by 2 on both: acc2 = sum_k h_k u[n-k] (u zero before the
   start), output m is acc2[2m + 1], then FIR_DROP bits dropped with
   round-half-to-even -> 16 bits.
4. Symbols: the decimated stream is cut into blocks of CP + N; the first CP
   samples of each block (the cyclic prefix) are discarded.
5. N-point FFT of the remaining N samples (radix-2^2 decimation in frequency,
   scaled, convergent): stages t with span L = N, N/4, ..., 4; for each group
   and j < L/4 with a_q = data[start + j + q*L/4]: u0 = a0 + a2, u2 = a0 - a2,
   u1 = a1 + a3, u3 = a1 - a3, m = -j*u3, y = (u0 + u1, u2 + m, u0 - u1, u2 - m);
   y_q times W^(q*j*N/L) unless the exponent is 0 or L == 4,
   W^k = (floor(cos(2*pi*k/N) * 2**15 + 1/2), floor(-sin(2*pi*k/N) * 2**15 + 1/2)):
   each product component p -> conv((p + 511) >> 10, s + 5), otherwise
   conv(y, s) (last stage with s == 3: conv(y >> 1, 2)); s = SCHEDULE[t],
   conv(v, s) = v / 2**s rounded half to even.  Natural frequency order.
6. CORDIC vectoring of each bin (x, y) = (Re, Im) as fractions with 14
   fraction bits: WI = 20 internal bits (18 data / 17 angle fraction bits),
   14 micro-rotations; atan(2**-i) and pi/2 rounded half up, -pi/2 truncated
   (NHALF), FOLD = HALF - NHALF.  Coarse step by quadrant (east: x - y >= 0,
   north: x + y >= 0): rot = 0, -NHALF, NHALF, FOLD with (x, y) -> (x, y),
   (-y, x), (y, -x), (-x, -y); then for i = 1..14: s = -1 if y >= 0 else +1,
   x, y, rot = x - s*(y >> i), y + s*(x >> i), rot + s*atan_i; rot > FOLD wraps
   by -2*FOLD.  magnitude = floor(x*K / 2**22), K = floor(prod_i (1 + 4**-i)**-1/2
   * 2**18 + 1/2); phase = floor(-rot / 2**4) (radians, 13 fraction bits).
Output per bin: (magnitude, phase).
"""

import math

import numpy as np

# params.yaml: phase_bits, pinc, osc_offset, cic_rate, cic_stages, fir_coefficients, fir_drop,
#              N, cp, schedule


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


OUT_BITS = 16
N_IT = OUT_BITS - 2
WI = OUT_BITS + math.ceil(math.log2(N_IT))
FZ = WI - 3
SHIFT = WI - OUT_BITS
HALF = math.floor(math.pi / 2 * 2 ** FZ + 0.5)
NHALF = math.floor(-math.pi / 2 * 2 ** FZ)
FOLD = HALF - NHALF
ATAN = [math.floor(math.atan(2.0 ** -i) * 2 ** FZ + 0.5) for i in range(1, N_IT + 1)]
GAIN = math.prod((1 + 2.0 ** (-2 * i)) ** -0.5 for i in range(1, N_IT + 1))
SCALE_BITS = OUT_BITS + 2
SCALE = math.floor(GAIN * 2 ** SCALE_BITS + 0.5)


def translate(x, y):
    x, y = x << SHIFT, y << SHIFT
    east, north = (x - y >= 0), (x + y >= 0)
    rot = np.select([east & north, east & ~north, ~east & north], [0, -NHALF, NHALF], FOLD)
    x, y = (np.select([east & north, east & ~north, ~east & north], [x, -y, y], -x),
            np.select([east & north, east & ~north, ~east & north], [y, x, -x], -y))
    for i, a in zip(range(1, N_IT + 1), ATAN):
        s = np.where(y >= 0, -1, 1)
        x, y, rot = x - s * (y >> i), y + s * (x >> i), rot + s * a
    rot = np.where(rot > FOLD, rot - 2 * FOLD, rot)
    return (x * SCALE) >> (SCALE_BITS + SHIFT), (-rot) >> SHIFT


def receive(zr, zi):
    n = np.arange(len(zr), dtype=np.int64)
    p = ((n + osc_offset) * pinc) % (1 << phase_bits)
    ang = 2 * np.pi * p / 2.0 ** phase_bits
    c = np.round(np.cos(ang) * (2 ** 15 - 2)).astype(np.int64)
    s = np.round(np.sin(ang) * (2 ** 15 - 2)).astype(np.int64)
    I, Q = (zr * c - zi * s) >> 15, (zr * s + zi * c) >> 15
    h = np.array([1], dtype=np.int64)
    for _ in range(cic_stages):
        h = np.convolve(h, np.ones(cic_rate, dtype=np.int64))
    out = []
    for v in (I, Q):
        u = np.convolve(v, h)[:len(v)][::cic_rate]
        acc = np.convolve(u.astype(object), np.array(fir_coefficients, dtype=object))[:len(u)][1::2]
        acc = np.array([int(a) for a in acc], dtype=np.int64)
        out.append(conv(acc, fir_drop))
    return out


def generate(samples, rng):
    over = cic_rate * 2
    per = (N + cp) * over
    symbols = max(4, -(-samples // per))
    # A test signal: QPSK OFDM symbols with cyclic prefix, 8x oversampled, on an IF carrier, plus noise.
    data = (np.where(rng.random((symbols, N)) < 0.5, -1, 1) + 1j * np.where(rng.random((symbols, N)) < 0.5, -1, 1))
    data[:, N // 2 - 6:N // 2 + 6] = 0                          # guard band
    td = np.fft.ifft(data, axis=1)
    td = np.concatenate([td[:, N - cp:], td], axis=1).ravel()
    up = np.repeat(td, over)
    t = np.arange(len(up))
    f0 = ((1 << phase_bits) - pinc) / 2.0 ** phase_bits
    sig = up * np.exp(2j * np.pi * f0 * t) * 6.0 * 32768 / np.sqrt(N)
    sig = sig + (rng.normal(0, 300, len(up)) + 1j * rng.normal(0, 300, len(up)))
    zr = np.clip(np.round(sig.real), -32768, 32767).astype(np.int64)
    zi = np.clip(np.round(sig.imag), -32768, 32767).astype(np.int64)
    zr[:32], zi[:32] = -32768, 32767                           # full-scale corner
    I, Q = receive(zr, zi)
    I, Q = I.reshape(symbols, N + cp)[:, cp:], Q.reshape(symbols, N + cp)[:, cp:]
    Xr, Xi = fft(I, Q)
    mag, ph = translate(Xr.ravel(), Xi.ravel())
    x = zr.astype(float) + 1j * zi.astype(float)
    return dict(x=x, y=np.column_stack([mag, ph]).astype(float), ready=np.repeat((np.arange(symbols) + 1) * per, N))
