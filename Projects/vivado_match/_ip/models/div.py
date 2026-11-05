"""Integer divider.

Each input sample is (dividend a, divisor b); b is never zero.  The output is
two scalars per sample, depending on ALGORITHM and REMAINDER:

  remainder (radix2, lutmult):  (q, r), q = a/b rounded toward zero and
        r = a - q*b (the dividend's sign), so a == q*b + r.  q is kept in
        DIVIDEND_BITS two's complement bits, so the one overflow,
        -2**(n-1) / -1, wraps to -2**(n-1).
  fractional, radix2:  (q, f), q as above and f the first fraction bits of
        the remaining r/b, rounded toward zero:
            f = trunc(r * 2**(F-1) / b)  when SIGNED (f is a signed fraction)
            f = trunc(r * 2**F / b)      when unsigned
  fractional, high_radix:  one fixed-point quotient Q = round(a * 2**F / b)
        (nearest; ties cannot occur for these widths), output as its integer
        part q = floor(Q / 2**F) and its F fraction bits f = Q mod 2**F
        (an unsigned field).
with F = FRACTIONAL_BITS.
"""

import numpy as np

# params.yaml: dividend_bits, divisor_bits, signed, algorithm, remainder, fractional_bits


def operand(rng, n, bits, nonzero=False):
    low, high = (-(1 << (bits - 1)), 1 << (bits - 1)) if signed else (0, 1 << bits)
    v = rng.integers(low, high, n, dtype=np.int64)
    v = v >> rng.integers(0, bits - 1, n)       # every magnitude, not just large ones
    if nonzero:
        v = np.where(v == 0, 1, v)
    return v.astype(object)


def trunc_div(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def wrap(q):
    """The quotient register is DIVIDEND_BITS wide: -2**(n-1) / -1 wraps to -2**(n-1)."""
    if not signed:
        return q
    m = 1 << dividend_bits
    q %= m
    return q - m if q >= m >> 1 else q


def divide(a, b):
    F = fractional_bits
    if algorithm == "high_radix":
        num, den = a << F, b
        if den < 0:
            num, den = -num, -den
        total = (2 * num + den) // (2 * den)              # nearest
        return total >> F, total & ((1 << F) - 1)
    q = trunc_div(a, b)
    r = a - q * b
    if remainder:
        return wrap(q), r
    return wrap(q), trunc_div(r << (F - 1 if signed else F), b)


def generate(samples, rng):
    a = operand(rng, samples, dividend_bits)
    b = operand(rng, samples, divisor_bits, nonzero=True)
    if signed and samples > 1:
        a[1], b[1] = -(1 << (dividend_bits - 1)), -1          # the quotient overflow
    y = [divide(p, q) for p, q in zip(a, b)]
    return dict(x=np.column_stack([a, b]).astype(float), y=np.array(y, dtype=float),
                ready=np.arange(1, samples + 1))
