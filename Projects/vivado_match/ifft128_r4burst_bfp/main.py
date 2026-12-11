"""Complex FFT (or inverse FFT) of frames of 2**nfft samples, natural order in and out.

Inputs are complex two's complement integers of IN_BITS bits.  Every output is
the transform, Y[k] ~= sum_n X[n] exp(-2j*pi*n*k/N) (forward) or with +j
(inverse, no 1/N), divided by 2**(total shift), in integers.  The arithmetic
is integer and exactly defined below; only the factorisation (ARCHITECTURE),
the scaling (SCALING) and the rounding (ROUNDING) decide the result.

Twiddle factors (TW = TWIDDLE_BITS, here 16):
    W^k = (C[k], S[k]),  C[k] = floor(cos(2*pi*k/N) * 2**(TW-1) + 1/2),
                         S[k] = floor(-sin(2*pi*k/N) * 2**(TW-1) + 1/2)
    (S negated for the inverse).  The value 2**(TW-1) (= 1.0) is allowed.
conv(v, s) is v / 2**s rounded to nearest, ties to even; >> is a floor shift.

SCALING
    unscaled  full growth: OUT_BITS = IN_BITS + nfft + 1, nothing discarded
              except at the twiddle products.
    scaled    a shift schedule (2 bits per stage, stage 0 first) divides each
              stage's results by 2**s; OUT_BITS = IN_BITS.
    bfp       block floating point: the core chooses the shifts per frame;
              every output sample carries the frame's block exponent
              (total shift) as a third value: y = (re, im, exponent).

ARCHITECTURE "pipelined": radix-2^2 decimation in frequency.  Stages t = 0..,
span L = N, N/4, ..., radix 4 (a last radix-2 stage when nfft is odd).  For
each group and j < L/r, with a_q = data[start + j + q*L/r]:
    u0 = a0 + a2, u2 = a0 - a2, u1 = a1 + a3, u3 = a1 - a3, m = -j*u3
    (+j for the inverse);  y = (u0 + u1, u2 + m, u0 - u1, u2 - m)
    radix 2: y = (a0 + a1, a0 - a1)
  y_q is then multiplied by W^(q*j*N/L) unless that exponent is 0 or L == r.
  With p the exact product component, the stage result is
    unscaled, truncation:   (p + 255) >> (TW-1)
    unscaled, convergent:   conv((p + 255) >> (TW-7), 6)
    scaled, truncation:     (p + 511) >> (TW-1+s)
    scaled, convergent:     conv((p + 511) >> (TW-6), s + 5)
  and an unmultiplied y is  y >> s  (truncation) or conv(y, s) (convergent;
  the final radix-4 stage with s = 3 uses conv(y >> 1, 2)).
  Output position of index k: the mixed-radix digit reversal of the stages.
  bfp: the unscaled transform Z is computed (unscaled rules above), the exponent is
  e = max(0, w - IN_BITS) with w the signed width of the largest |Z|, and the
  outputs are conv(Z, e) saturated to IN_BITS bits.

ARCHITECTURE "radix4_burst" / "radix2_burst" / "radix2_lite": decimation in
time, inputs in digit-reversed order, radix-4 stages (radix-2 burst/lite:
radix-2 stages; radix-4 with odd nfft ends with one radix-2 stage).  A stage
combines r blocks b_0..b_{r-1} of length h into r*h outputs:
    P_t[j] = b_t[j] * W^(t*j*N/(r*h))              (exact, t >= 1)
    Y_q[j] = conv_or_floor( (b_0[j] << 3) + sum_t R(rot_{t*q}(P_t[j])), s + 3 )
  rot_n multiplies by (-j)^n (radix 2: by (-1)^n; +j for the inverse), and
  every real/imaginary component c of a rotated product is rounded on its own:
    R(c) = (c + 2047) >> (TW-4)  when c is +p,  (c + 2048) >> (TW-4)  when -p.
  The final shift uses >> (truncation) or conv (convergent).
  bfp: each stage's shift s is chosen from the stage's input: with
  m = max over all real and imaginary values v of (v if v >= 0 else -v-1),
  s = the number of thresholds T_1 < T_2 < T_3 that m reaches, where
  T_i = floor(2**(IN_BITS-2+i) / g / 256) * 256 and g is the worst-case growth
  of the stage: 2 (radix 2) or 4 (radix 4) for the first stage, 1 + sqrt(2)
  (radix 2) or 1 + 3*sqrt(2) (radix 4) for the others.

RUNTIME (when params.runtime): each frame is preceded by one complex header
sample (nfft, forward + 2 * schedule) — the transform length, direction
(forward = 1) and, when scaled, the 2-bit-per-stage shift schedule for that
frame.  Otherwise every frame has length N, direction and schedule fixed by
params.
"""

import math

import numpy as np

# params.yaml: N, architecture, scaling, rounding, runtime, inverse, schedule, min_N,
#              in_bits, twiddle_bits, out_bits

TW = twiddle_bits
CONV = rounding == "convergent"


def conv(v, s):
    if np.ndim(s) == 0 and s == 0:
        return v
    q = v >> s
    r = v - (q << s)
    h = 1 << (s - 1)
    return q + ((r > h) | ((r == h) & ((q & 1) == 1)))


def twiddles(n, inverse):
    k = np.arange(n)
    one = 1 << (TW - 1)
    c = np.floor(np.cos(2 * np.pi * k / n) * one + 0.5).astype(np.int64)
    s = np.floor(-np.sin(2 * np.pi * k / n) * one + 0.5).astype(np.int64)
    return c, (-s if inverse else s)


def width(v):
    v = int(v)
    return (v.bit_length() if v >= 0 else (~v).bit_length()) + 1


# ------------------------------------------------------------------ pipelined
def pipelined(re, im, nf, inverse, sched, mode):
    n = 1 << nf
    F = re.shape[0]
    sg = -1 if inverse else 1
    wr_all, wi_all = twiddles(n, inverse)
    rad = [4] * (nf // 2) + ([2] if nf % 2 else [])
    L = n
    for st, r in enumerate(rad):
        q = L // r
        xr, xi = re.reshape(F, n // L, r, q), im.reshape(F, n // L, r, q)
        if r == 4:
            a = [(xr[:, :, t, :], xi[:, :, t, :]) for t in range(4)]
            u0 = (a[0][0] + a[2][0], a[0][1] + a[2][1])
            u2 = (a[0][0] - a[2][0], a[0][1] - a[2][1])
            u1 = (a[1][0] + a[3][0], a[1][1] + a[3][1])
            u3 = (a[1][0] - a[3][0], a[1][1] - a[3][1])
            m = (sg * u3[1], -sg * u3[0])
            yr = np.stack([u0[0] + u1[0], u2[0] + m[0], u0[0] - u1[0], u2[0] - m[0]], axis=2)
            yi = np.stack([u0[1] + u1[1], u2[1] + m[1], u0[1] - u1[1], u2[1] - m[1]], axis=2)
        else:
            yr = np.stack([xr[:, :, 0] + xr[:, :, 1], xr[:, :, 0] - xr[:, :, 1]], axis=2)
            yi = np.stack([xi[:, :, 0] + xi[:, :, 1], xi[:, :, 0] - xi[:, :, 1]], axis=2)
        s = sched[st] if mode == "scaled" else 0
        if mode == "scaled":
            last = st == len(rad) - 1 and r == 4
            if CONV:
                br, bi = (conv(yr >> 1, 2), conv(yi >> 1, 2)) if (s == 3 and last) else (conv(yr, s), conv(yi, s))
            else:
                br, bi = yr >> s, yi >> s
        else:
            br, bi = yr, yi
        if L > r:
            k = (np.arange(r)[:, None] * np.arange(q)[None, :]) * (n // L)
            wr, wi = wr_all[k % n][None, None], wi_all[k % n][None, None]
            pr, pi = yr * wr - yi * wi, yr * wi + yi * wr
            if mode != "scaled":     # unscaled, and the unscaled pass of bfp
                fn = (lambda p: conv((p + 255) >> (TW - 7), 6)) if CONV else (lambda p: (p + 255) >> (TW - 1))
            elif CONV:
                fn = lambda p: conv((p + 511) >> (TW - 6), s + 5)
            else:
                fn = lambda p: (p + 511) >> (TW - 1 + s)
            use = ((k % n) != 0)[None, None]
            br, bi = np.where(use, fn(pr), br), np.where(use, fn(pi), bi)
        re, im = br.reshape(F, n), bi.reshape(F, n)
        L = q
    pos = np.zeros(n, np.int64)
    rem, span = np.arange(n), n
    for r in rad:
        span //= r
        pos += (rem % r) * span
        rem //= r
    return re[:, pos], im[:, pos]


# ------------------------------------------------------------------ burst
ROT = {0: ((1, 0), (1, 1)), 1: ((1, 1), (-1, 0)), 2: ((-1, 0), (-1, 1)), 3: ((-1, 1), (1, 0))}


def burst(re, im, nf, inverse, sched, mode, radix):
    n = 1 << nf
    order = [2] * nf if radix == 2 else ([2] if nf % 2 else []) + [4] * (nf // 2)  # top level first
    perm = np.zeros(n, np.int64)
    for p in range(n):
        idx, rem, span, mult = 0, p, n, 1
        for r in order:
            span //= r
            idx += (rem // span) * mult
            rem %= span
            mult *= r
        perm[p] = idx
    re, im = re[:, perm], im[:, perm]
    F = re.shape[0]
    wr_all, wi_all = twiddles(n, inverse)
    G = 3
    h, exps = 1, np.zeros(F, np.int64)
    for st, r in enumerate(reversed(order)):
        L = h * r
        xr, xi = re.reshape(F, n // L, r, h), im.reshape(F, n // L, r, h)
        j = np.arange(h)
        prods = [None]
        for t in range(1, r):
            kk = (t * j * (n // L)) % n
            wr, wi = wr_all[kk], wi_all[kk]
            prods.append((xr[:, :, t] * wr - xi[:, :, t] * wi, xr[:, :, t] * wi + xi[:, :, t] * wr))
        accs = []
        for q in range(r):
            ar, ai = xr[:, :, 0] << G, xi[:, :, 0] << G
            for t in range(1, r):
                rot = (t * q * (4 // r)) % 4
                if inverse and rot % 2:
                    rot = (rot + 2) % 4
                (s1, c1), (s2, c2) = ROT[rot]
                v1, v2 = s1 * prods[t][c1], s2 * prods[t][c2]
                ar = ar + ((v1 + (2047 if s1 > 0 else 2048)) >> (TW - 1 - G))
                ai = ai + ((v2 + (2047 if s2 > 0 else 2048)) >> (TW - 1 - G))
            accs.append((ar, ai))
        if mode == "bfp":
            v = np.concatenate([xr.reshape(F, -1), xi.reshape(F, -1)], axis=1)
            m = np.where(v >= 0, v, ~v).max(axis=1)
            if st == 0:
                g = 4 if r == 4 else 2
            else:
                g = 1 + 3 * math.sqrt(2) if radix == 4 else 1 + math.sqrt(2)
            s = np.zeros(F, np.int64)
            for i in (1, 2, 3):
                s += m >= math.floor(2 ** (in_bits - 2 + i) / g / 256) * 256
            exps += s
            s = s[:, None, None]
        else:
            s = sched[st] if mode == "scaled" else 0
        out = [(conv(a, s + G), conv(b, s + G)) if CONV else (a >> (s + G), b >> (s + G)) for a, b in accs]
        re = np.stack([o[0] for o in out], axis=2).reshape(F, n)
        im = np.stack([o[1] for o in out], axis=2).reshape(F, n)
        h = L
    return re, im, exps


# ------------------------------------------------------------------ one frame
def transform(re, im, nf, forward, sched):
    """re, im: (frames, 2**nf) int64 -> (re, im, exponent per frame)."""
    inverse = not forward
    F = re.shape[0]
    if architecture == "pipelined":
        if scaling == "bfp":
            zr, zi = pipelined(re, im, nf, inverse, None, "bfp")
            exps = np.zeros(F, np.int64)
            lo, hi = -(1 << (in_bits - 1)), (1 << (in_bits - 1)) - 1
            for f in range(F):
                w = max(width(zr[f].max()), width(zr[f].min()), width(zi[f].max()), width(zi[f].min()))
                e = max(0, w - in_bits)
                exps[f] = e
                zr[f] = np.clip(conv(zr[f], e), lo, hi)
                zi[f] = np.clip(conv(zi[f], e), lo, hi)
            return zr, zi, exps
        yr, yi = pipelined(re, im, nf, inverse, sched, scaling)
        return yr, yi, np.zeros(F, np.int64)
    radix = 4 if architecture == "radix4_burst" else 2
    return burst(re, im, nf, inverse, sched, scaling, radix)


def safe_schedule(nf, rng):
    """A random shift schedule that cannot overflow: at least the worst-case growth per stage."""
    if architecture == "pipelined" or architecture == "radix4_burst":
        stages = (nf + 1) // 2
        sched = [int(v) for v in rng.integers(2, 4, stages)]
        sched[0] = 3
        if nf % 2:
            sched[-1] = 1
        return sched
    sched = [int(v) for v in rng.integers(1, 3, nf)]
    sched[0] = 2
    return sched


def pack(sched):
    return sum(s << (2 * i) for i, s in enumerate(sched))


def generate(samples, rng):
    half = 1 << (in_bits - 1)
    nf_max = int(math.log2(N))
    xs, ys, ready, used = [], [], [], 0
    first = True
    while used < samples:
        if runtime:
            nf = int(rng.integers(int(math.log2(min_N)), nf_max + 1))
            forward = bool(rng.integers(0, 2))
            sched = safe_schedule(nf, rng) if scaling == "scaled" else []
        else:
            nf, forward = nf_max, not inverse
            sched = list(schedule) if scaling == "scaled" else []
        n = 1 << nf
        re = rng.integers(-half, half, (1, n), dtype=np.int64)
        im = rng.integers(-half, half, (1, n), dtype=np.int64)
        if first:                         # full-scale corner: largest growth
            re[0, :], im[0, :] = -half, -half
            first = False
        elif rng.random() < 0.25:         # small frames exercise the block exponent
            shift = int(rng.integers(1, in_bits - 2))
            re, im = re >> shift, im >> shift
        yr, yi, e = transform(re, im, nf, forward, sched)
        if runtime:
            xs.append(np.array([complex(nf, int(forward) + 2 * pack(sched))]))
            used += 1
        xs.append(re[0] + 1j * im[0])
        used += n
        if scaling == "bfp":
            ys.append(np.column_stack([yr[0], yi[0], np.full(n, e[0])]).astype(float))
        else:
            ys.append(yr[0].astype(float) + 1j * yi[0].astype(float))
        ready.append(np.full(n, used))
    return dict(x=np.concatenate(xs), y=np.concatenate(ys), ready=np.concatenate(ready))
