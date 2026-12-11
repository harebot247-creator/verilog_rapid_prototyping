"""IEEE-754 binary64 ("double") arithmetic operator.

Every double is carried as two 32-bit unsigned scalars, low word first:
bits = lo + 2**32 * hi.  One input sample holds the operands (a, b[, c]) as
(a_lo, a_hi, b_lo, b_hi[, c_lo, c_hi]); one output sample is (r_lo, r_hi).

OPERATION is add (a + b), sub (a - b), mul (a * b), div (a / b),
sqrt (sqrt(a)) or fma (a * b + c with a single rounding).

Arithmetic is IEEE round-to-nearest, ties to even, of the exact result, with
these hardware conventions:
  * subnormal inputs are read as zero of the same sign;
  * a result whose rounded magnitude is below 2**-1022 (the smallest normal
    number) is replaced by zero of the same sign (flush to zero);
  * every NaN result is the single quiet NaN 0x7FF8000000000000;
  * the sign of an exact zero sum is + unless both addends are -0 (IEEE).
"""

import math
from fractions import Fraction

import numpy as np

# params.yaml: operation

EBITS, MBITS, BIAS = 11, 52, 1023
NAN = 0x7FF8000000000000
INF = 0x7FF0000000000000


def decode(bits):
    """64-bit pattern -> ('nan' | 'inf' | 'zero' | 'num', sign, Fraction magnitude)."""
    sign = bits >> 63
    exp = (bits >> MBITS) & 0x7FF
    mant = bits & ((1 << MBITS) - 1)
    if exp == 0x7FF:
        return ("nan" if mant else "inf"), sign, None
    if exp == 0:
        return "zero", sign, Fraction(0)             # subnormals read as zero
    return "num", sign, Fraction((1 << MBITS) | mant) * Fraction(2) ** (exp - BIAS - MBITS)


def encode(sign, value):
    """Exact non-negative Fraction magnitude -> rounded, flushed bit pattern."""
    if value == 0:
        return sign << 63
    exp = value.numerator.bit_length() - value.denominator.bit_length()
    if Fraction(2) ** exp > value:
        exp -= 1
    elif Fraction(2) ** (exp + 1) <= value:
        exp += 1
    scaled = value / Fraction(2) ** (exp - MBITS)            # in [2**52, 2**53)
    mant = scaled.numerator // scaled.denominator
    rest = scaled - mant
    if rest > Fraction(1, 2) or (rest == Fraction(1, 2) and mant & 1):
        mant += 1
    if mant >> (MBITS + 1):
        mant >>= 1
        exp += 1
    biased = exp + BIAS
    if biased <= 0:
        return sign << 63                                     # flush to zero
    if biased >= 0x7FF:
        return (sign << 63) | INF                             # overflow to infinity
    return (sign << 63) | (biased << MBITS) | (mant & ((1 << MBITS) - 1))


def signed(kind_sign_value):
    kind, sign, value = kind_sign_value
    return -value if sign else value


def add(a, b):
    (ka, sa, va), (kb, sb, vb) = a, b
    if "nan" in (ka, kb) or (ka == kb == "inf" and sa != sb):
        return NAN
    if ka == "inf":
        return (sa << 63) | INF
    if kb == "inf":
        return (sb << 63) | INF
    total = signed(a) + signed(b)
    if total == 0:
        return (1 << 63) if (sa and sb) else 0
    return encode(1 if total < 0 else 0, abs(total))


def mul(a, b):
    (ka, sa, va), (kb, sb, vb) = a, b
    s = sa ^ sb
    if "nan" in (ka, kb) or {ka, kb} == {"inf", "zero"}:
        return NAN
    if "inf" in (ka, kb):
        return (s << 63) | INF
    return encode(s, va * vb)


def div(a, b):
    (ka, sa, va), (kb, sb, vb) = a, b
    s = sa ^ sb
    if "nan" in (ka, kb) or (ka == kb == "inf") or (ka == kb == "zero"):
        return NAN
    if ka == "inf" or kb == "zero":
        return (s << 63) | INF
    if kb == "inf" or ka == "zero":
        return s << 63
    return encode(s, va / vb)


def sqrt(a):
    ka, sa, va = a
    if ka == "nan" or (sa and ka != "zero"):
        return NAN
    if ka == "zero":
        return sa << 63
    if ka == "inf":
        return INF
    # v = m * 2**e exactly (m odd or even integer, e even after adjustment)
    m, e = va.numerator, -(va.denominator.bit_length() - 1)
    if e % 2:
        m, e = m << 1, e - 1
    m, e = m << 120, e - 120                                  # 60 extra result bits
    root = math.isqrt(m)
    value = Fraction(root) * Fraction(2) ** (e // 2)
    if root * root != m:                                      # inexact: sticky half step
        value += Fraction(1, 2) * Fraction(2) ** (e // 2)
    return encode(0, value)


def fma(a, b, c):
    (ka, sa, va), (kb, sb, vb), (kc, sc, vc) = a, b, c
    sp = sa ^ sb
    if "nan" in (ka, kb, kc) or {ka, kb} == {"inf", "zero"}:
        return NAN
    if "inf" in (ka, kb):
        if kc == "inf" and sc != sp:
            return NAN
        return (sp << 63) | INF
    if kc == "inf":
        return (sc << 63) | INF
    total = (-1 if sp else 1) * va * vb + signed(c)
    if total == 0:
        return (1 << 63) if (sp and sc) else 0
    return encode(1 if total < 0 else 0, abs(total))


def random_doubles(rng, n, low_exp, high_exp):
    """Random normal doubles with |x| in [2**low_exp, 2**high_exp), both signs, plus
    a sprinkling of zeros, infinities, NaNs and subnormals."""
    sign = rng.integers(0, 2, n).astype(object)
    exp = rng.integers(low_exp + BIAS, high_exp + BIAS, n).astype(object)
    mant = [int(v) for v in rng.integers(0, 1 << 52, n, dtype=np.uint64)]
    bits = [(int(s) << 63) | (int(e) << MBITS) | m for s, e, m in zip(sign, exp, mant)]
    kinds = rng.random(n)
    for i in range(n):
        if kinds[i] < 0.005:
            bits[i] = int(sign[i]) << 63
        elif kinds[i] < 0.01:
            bits[i] = (int(sign[i]) << 63) | INF
        elif kinds[i] < 0.013:
            bits[i] = (int(sign[i]) << 63) | (mant[i] | 1)            # subnormal
        elif kinds[i] < 0.015:
            bits[i] = INF | (mant[i] | 1)                             # NaN
    return bits


def generate(samples, rng):
    n = samples
    if operation == "sqrt":
        ops = [random_doubles(rng, n, -1000, 1000)]
    elif operation == "fma":
        ops = [random_doubles(rng, n, -300, 300) for _ in range(3)]
        # a*b close to -c: massive cancellation
        close = rng.random(n) < 0.3
        for i in np.nonzero(close)[0]:
            prod = decode(ops[0][i])[2] * decode(ops[1][i])[2] if decode(ops[0][i])[0] == decode(ops[1][i])[0] == "num" else None
            if prod:
                sgn = decode(ops[0][i])[1] ^ decode(ops[1][i])[1]
                ops[2][i] = encode(1 - sgn, prod) ^ int(rng.integers(0, 1 << 8))
    else:
        span = (-500, 500) if operation in ("mul", "div") else (-60, 60)
        ops = [random_doubles(rng, n, *span) for _ in range(2)]
        if operation in ("add", "sub"):
            close = rng.random(n) < 0.3          # cancellation and alignment
            for i in np.nonzero(close)[0]:
                ops[1][i] = ops[0][i] ^ int(rng.integers(0, 1 << 12)) ^ ((1 << 63) if operation == "add" else 0)
        if operation in ("mul", "div"):
            tiny = rng.random(n) < 0.05          # results near the underflow threshold
            for i in np.nonzero(tiny)[0]:
                ops[0][i] = (ops[0][i] & ~(0x7FF << MBITS)) | (int(rng.integers(1, 40)) << MBITS)
    d = [[decode(v) for v in op] for op in ops]
    if operation == "add":
        y = [add(a, b) for a, b in zip(*d)]
    elif operation == "sub":
        y = [add(a, (b[0], b[1] ^ 1, b[2])) for a, b in zip(*d)]
    elif operation == "mul":
        y = [mul(a, b) for a, b in zip(*d)]
    elif operation == "div":
        y = [div(a, b) for a, b in zip(*d)]
    elif operation == "sqrt":
        y = [sqrt(a) for a in d[0]]
    else:
        y = [fma(a, b, c) for a, b, c in zip(*d)]
    words = lambda v: (v & 0xFFFFFFFF, v >> 32)
    x = np.array([[w for op in ops for w in words(op[i])] for i in range(n)], dtype=np.float64)
    y = np.array([words(v) for v in y], dtype=np.float64)
    return dict(x=x, y=y, ready=np.arange(1, n + 1))
