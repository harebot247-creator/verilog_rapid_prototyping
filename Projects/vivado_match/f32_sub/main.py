"""IEEE-754 floating-point operator (binary32 "f32" / binary16 "f16").

Every input and output scalar is the raw bit pattern of a number (or of a
two's complement fixed-point value for the conversions), carried as an
unsigned integer.  OPERATION is one of

    add, sub, mul / mul_dsp / mul_lut, div, sqrt, fma (a*b + c, one rounding),
    lt / gt / eq (1 when a < b, a > b, a == b; NaN compares false),
    from_s32 / from_q16_16 / from_q8_8 (fixed point to f32),
    to_s32 / to_q8_24 (f32 to fixed point), to_f16 / to_f32 (format change)

with the f32_ or f16_ prefix of the project name giving the format.

Arithmetic is IEEE round-to-nearest-even with these hardware conventions:
  * subnormal inputs are read as zero of the same sign, and results whose
    magnitude is below the smallest normal number are flushed to zero;
  * every NaN result is the single quiet NaN pattern NAN_BITS;
  * fixed-point results round to nearest, ties to even, and saturate.
"""

from fractions import Fraction

import numpy as np

# params.yaml: operation, width (operand format: 32 or 16), and int_bits, frac_bits
# for the fixed-point conversions

KIND = {16: (np.float16, np.uint16, 5, 10), 32: (np.float32, np.uint32, 8, 23)}


def spec(width):
    ftype, utype, ebits, mbits = KIND[width]
    return ftype, utype, ebits, mbits


def nan_bits(width):
    return 0x7FC00000 if width == 32 else 0x7E00


def decode(bits, width):
    """Bit patterns -> float64 values, subnormals flushed to signed zero."""
    ftype, utype, ebits, mbits = spec(width)
    bits = np.asarray(bits, dtype=np.uint64).astype(utype)
    exponent = (bits.astype(np.uint64) >> mbits) & ((1 << ebits) - 1)
    sign = (bits.astype(np.uint64) >> (width - 1)) & 1
    with np.errstate(invalid="ignore"):          # NaN patterns are legal inputs
        value = bits.view(ftype).astype(np.float64)
    return np.where(exponent == 0, np.where(sign == 1, -0.0, 0.0), value)


def encode(values, width):
    """float64 values (already exactly representable or to be rounded RNE) -> bit patterns."""
    ftype, utype, ebits, mbits = spec(width)
    with np.errstate(over="ignore", invalid="ignore"):
        rounded = np.asarray(values, dtype=np.float64).astype(ftype)
    bits = rounded.view(utype).astype(np.uint64)
    exponent = (bits >> mbits) & ((1 << ebits) - 1)
    sign = bits >> (width - 1)
    bits = np.where(exponent == 0, sign << (width - 1), bits)       # flush to zero
    bits = np.where(np.isnan(rounded), nan_bits(width), bits)
    return bits


def round_fraction(value: Fraction, width) -> int:
    """Exact rational -> bit pattern, round to nearest even, flush, overflow to infinity."""
    _, _, ebits, mbits = spec(width)
    bias = (1 << (ebits - 1)) - 1
    sign = 1 if value < 0 else 0
    value = abs(value)
    if value == 0:
        return sign << (width - 1)
    exp = value.numerator.bit_length() - value.denominator.bit_length()
    if Fraction(2) ** exp > value:
        exp -= 1
    while Fraction(2) ** (exp + 1) <= value:
        exp += 1
    scaled = value / Fraction(2) ** (exp - mbits)          # in [2**mbits, 2**(mbits+1))
    mant = scaled.numerator // scaled.denominator
    rest = scaled - mant
    if rest > Fraction(1, 2) or (rest == Fraction(1, 2) and mant & 1):
        mant += 1
    if mant >> (mbits + 1):
        mant >>= 1
        exp += 1
    biased = exp + bias
    if biased <= 0:
        return sign << (width - 1)
    if biased >= (1 << ebits) - 1:
        return (sign << (width - 1)) | (((1 << ebits) - 1) << mbits)
    return (sign << (width - 1)) | (biased << mbits) | (mant & ((1 << mbits) - 1))


def random_floats(rng, n, width, low_exp, high_exp):
    """Bit patterns of random normal numbers with |x| in [2**low_exp, 2**high_exp), both signs,
    with a sprinkling of zeros, infinities and subnormals."""
    _, _, ebits, mbits = spec(width)
    bias = (1 << (ebits - 1)) - 1
    sign = rng.integers(0, 2, n, dtype=np.uint64)
    exponent = rng.integers(low_exp + bias, high_exp + bias, n).astype(np.uint64)
    mant = rng.integers(0, 1 << mbits, n, dtype=np.uint64)
    bits = (sign << (width - 1)) | (exponent << mbits) | mant
    special = rng.random(n) < 0.02
    kinds = rng.integers(0, 3, n)
    bits = np.where(special & (kinds == 0), sign << (width - 1), bits)                      # zero
    bits = np.where(special & (kinds == 1), (sign << (width - 1)) | (((1 << ebits) - 1) << mbits), bits)  # inf
    bits = np.where(special & (kinds == 2), (sign << (width - 1)) | (mant & ((1 << mbits) - 1) | 1), bits)  # subnormal
    return bits


def to_fixed(values, int_bits, frac_bits):
    total = int_bits + frac_bits
    scaled = np.asarray(values, dtype=np.float64) * 2.0 ** frac_bits
    q = np.rint(scaled)                                   # round half to even
    low, high = -(2 ** (total - 1)), 2 ** (total - 1) - 1
    q = np.clip(np.nan_to_num(q, nan=0.0, posinf=high, neginf=low), low, high).astype(np.int64)
    return q.astype(np.uint64) & np.uint64((1 << total) - 1)


def generate(samples, rng):
    name = operation
    n = samples
    if name in ("add", "sub", "mul", "mul_dsp", "mul_lut", "div", "fma", "lt", "gt", "eq"):
        w = width
        span = (-20, 20) if w == 32 else (-6, 7)
        ops = [random_floats(rng, n, w, *span) for _ in range(3 if name == "fma" else 2)]
        if name in ("add", "sub", "lt", "gt", "eq"):
            # Nearby magnitudes exercise cancellation and alignment.
            close = rng.random(n) < 0.3
            ops[1] = np.where(close, ops[0] ^ rng.integers(0, 1 << 6, n, dtype=np.uint64), ops[1])
        a, b = decode(ops[0], w), decode(ops[1], w)
        with np.errstate(all="ignore"):
            if name == "add":
                y = encode(a + b, w)
            elif name == "sub":
                y = encode(a - b, w)
            elif name.startswith("mul"):
                y = encode(a * b, w)
            elif name == "div":
                y = encode(a / b, w)
            elif name in ("lt", "gt", "eq"):
                if name == "eq":       # equal values, not just equal patterns: +0 == -0
                    ops[1] = np.where(rng.random(n) < 0.3, ops[0], ops[1])
                    b = decode(ops[1], w)
                y = {"lt": a < b, "gt": a > b, "eq": a == b}[name].astype(np.uint64)
            else:
                c = decode(ops[2], w)
                y = np.array([fma_bits(p, q, r, w) for p, q, r in zip(a, b, c)], dtype=np.uint64)
        return pack(ops, y, n)
    if name == "sqrt":
        a_bits = random_floats(rng, n, width, *((-40, 40) if width == 32 else (-14, 15)))
        with np.errstate(all="ignore"):
            y = encode(np.sqrt(decode(a_bits, width)), width)
        return pack([a_bits], y, n)
    if name in ("from_s32", "from_q16_16", "from_q8_8"):
        total = int_bits + frac_bits
        raw = rng.integers(-(1 << (total - 1)), 1 << (total - 1), n, dtype=np.int64)
        raw = raw >> rng.integers(0, total - 1, n)       # all magnitudes
        y = encode(raw.astype(np.float64) / 2.0 ** frac_bits, 32)
        return pack([raw.astype(np.uint64) & np.uint64((1 << total) - 1)], y, n)
    if name in ("to_s32", "to_q8_24"):
        a_bits = random_floats(rng, n, 32, -frac_bits - 2, int_bits - 1)
        return pack([a_bits], to_fixed(decode(a_bits, 32), int_bits, frac_bits), n)
    if name == "to_f16":
        a_bits = random_floats(rng, n, 32, -16, 17)
        return pack([a_bits], encode(decode(a_bits, 32), 16), n)
    if name == "to_f32":
        a_bits = random_floats(rng, n, 16, -14, 16)
        return pack([a_bits], encode(decode(a_bits, 16), 32), n)
    raise ValueError(name)


def fma_bits(a, b, c, width):
    if not (np.isfinite(a) and np.isfinite(b) and np.isfinite(c)):
        with np.errstate(all="ignore"):
            return int(encode(np.array([a * b + c]), width)[0])
    exact = Fraction(a) * Fraction(b) + Fraction(c)
    if exact == 0:
        # IEEE: exact zero sum is +0 unless both a*b and c are -0.
        negative = (np.signbit(a) ^ np.signbit(b)) and np.signbit(c)
        return (1 << (width - 1)) if negative else 0
    return round_fraction(exact, width)


def pack(ops, y, n):
    x = np.column_stack(ops) if len(ops) > 1 else ops[0]
    return dict(x=np.asarray(x, dtype=np.float64), y=np.asarray(y, dtype=np.float64), ready=np.arange(1, n + 1))
