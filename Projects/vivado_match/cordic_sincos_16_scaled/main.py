"""Bit-exact CORDIC (COordinate Rotation DIgital Computer) functions.

All scalars are two's complement integer codes:
  x, y, cos, sin, cosh, sinh, magnitude ("1QN"):  value * 2**(bits-2)
  phase ("2QN"):  radians * 2**(bits-3), or, with PHASE_UNITS
                  scaled_radians, (radians / pi) * 2**(bits-3)
  square_root:    unsigned codes, see sqrt() below

Datapath (identical for every function):
  N    = OUT_BITS - 2 micro-rotations, i = 1 .. N
  WI   = OUT_BITS + ceil(log2(N)) bits internally; data keeps WI-2 fraction
         bits, angles WI-3
  atan table and the constants pi/2, pi/4, pi: round(angle * 2**(WI-3));
         the constant -pi/2 is floor(-pi/2 * 2**(WI-3)) (truncated), and the
         coarse fold by pi uses (pi/2) - (-pi/2), both constants as above
  shifts are arithmetic (floor); a micro-rotation goes "up" (d=+1) when the
         residual angle is >= 0 (rotation modes) or y < 0 (vectoring modes)
  final  results are reduced from WI to OUT_BITS by ROUND (truncate = floor,
         round_pos_inf = half up, round_pos_neg_inf = half away from zero,
         nearest_even = half to even)
The coarse rotation that extends the circular modes to the full circle is
documented in rotate() and translate().
"""

import math

import numpy as np

# params.yaml: function, in_bits, out_bits, round, compensate, phase_units, data_format, inputs, outputs

N_ITER = out_bits - 2
WI = out_bits + math.ceil(math.log2(N_ITER))
FZ = WI - 3                      # internal angle fraction bits
FD = WI - 2                      # internal data fraction bits
SHIFT = WI - out_bits
UNIT = math.pi if phase_units == "scaled_radians" else 1.0


def enc(angle):
    """Internal angle code, rounded half up."""
    return math.floor(angle / UNIT * 2 ** FZ + 0.5)


PI, HALF, QUARTER = enc(math.pi), enc(math.pi / 2), enc(math.pi / 4)
NHALF = math.floor(-math.pi / 2 / UNIT * 2 ** FZ)     # -pi/2 is truncated, not rounded
FOLD = HALF - NHALF
ATAN = [enc(math.atan(2.0 ** -i)) for i in range(1, N_ITER + 1)]
GAIN = math.prod((1 + 2.0 ** (-2 * i)) ** -0.5 for i in range(1, N_ITER + 1))   # 1/An


def reduce(v, shift=SHIFT):
    """Drop `shift` fraction bits with the configured rounding."""
    if shift <= 0:
        return v << -shift
    half = 1 << (shift - 1)
    q, r = v >> shift, v & ((1 << shift) - 1)
    if round == "truncate":
        return q
    if round == "round_pos_inf":
        return q + (r >= half)
    if round == "round_pos_neg_inf":
        return q + ((r > half) | ((r == half) & (v >= 0)))
    return q + ((r > half) | ((r == half) & (q & 1 == 1)))          # nearest_even


def scale_in(v, bits):
    """Input codes (bits-2 or bits-3 fraction bits) -> internal width."""
    return v << (WI - bits) if WI >= bits else v >> (bits - WI)


def micro_rotate(x, y, z):
    for i, a in zip(range(1, N_ITER + 1), ATAN):
        d = np.where(z >= 0, 1, -1)
        x, y, z = x - d * (y >> i), y + d * (x >> i), z - d * a
    return x, y


def coarse(z):
    """Fold a full-circle angle into [-pi/4, pi/4]: first by FOLD when |z| > pi/2,
    then by pi/2 (constant HALF, or NHALF for the -pi/2 rotation)."""
    flip = np.abs(z) > HALF
    z = np.where(flip, z - np.sign(z) * FOLD, z)
    k = np.where(z > QUARTER, 1, np.where(z < -QUARTER, 3, 0))
    z = z - np.select([k == 1, k == 3], [HALF, NHALF], 0)
    return z, k, flip


def uncoarse(x, y, k, flip):
    """Undo coarse() on a rotated vector (before the final rounding)."""
    x, y = (np.select([k == 1, k == 3], [-y, y], x), np.select([k == 1, k == 3], [x, -x], y))
    return np.where(flip, -x, x), np.where(flip, -y, y)


def rotate(x, y, phase):
    z, k, flip = coarse(scale_in(phase, in_bits))
    x, y = micro_rotate(scale_in(x, in_bits), scale_in(y, in_bits), z)
    x, y = uncoarse(x, y, k, flip)
    if compensate:      # one rounding from the full product with 1/An
        return reduce(x * SCALE, SCALE_BITS + SHIFT), reduce(y * SCALE, SCALE_BITS + SHIFT)
    return reduce(x), reduce(y)


SCALE_BITS = out_bits + 2
SCALE = math.floor(GAIN * 2 ** SCALE_BITS + 0.5)     # 1/An rounded to OUT_BITS+2 fraction bits


def sin_cos(phase):
    z, k, flip = coarse(scale_in(phase, in_bits))
    x0 = math.floor(GAIN * 2 ** FD + 0.5)
    x, y = micro_rotate(np.full(len(z), x0, dtype=np.int64), np.zeros(len(z), dtype=np.int64), z)
    x, y = uncoarse(x, y, k, flip)
    return reduce(x), reduce(y)


def translate(x, y):
    """Vectoring: rotate (x, y) onto the positive x axis, accumulating the angle."""
    x, y = scale_in(x, in_bits), scale_in(y, in_bits)
    east, north = (x - y >= 0), (x + y >= 0)
    # Accumulated rotation: +pi/2 is -NHALF here (a ceiling), -pi/2 is NHALF, pi is FOLD.
    rot = np.select([east & north, east & ~north, ~east & north], [0, -NHALF, NHALF], FOLD)
    x, y = (np.select([east & north, east & ~north, ~east & north], [x, -y, y], -x),
            np.select([east & north, east & ~north, ~east & north], [y, x, -x], -y))
    for i, a in zip(range(1, N_ITER + 1), ATAN):
        s = np.where(y >= 0, -1, 1)
        x, y, rot = x - s * (y >> i), y + s * (x >> i), rot + s * a
    rot = np.where(rot > FOLD, rot - 2 * FOLD, rot)
    mag = reduce(x * SCALE, SCALE_BITS + SHIFT) if compensate else reduce(x)
    return mag, reduce(-rot)


def compute(lanes):
    """Input lanes (integer codes) -> output lanes, per FUNCTION."""
    if function == "rotate":
        return rotate(*lanes)
    if function == "sin_and_cos":
        c, s = sin_cos(lanes[0])
        return c, s
    if function == "translate":
        return translate(*lanes)
    if function == "arc_tan":
        return (translate(*lanes)[1],)
    if function == "square_root":
        return (square_root(lanes[0]),)
    raise NotImplementedError(function)


def square_root(v):
    """unsignedinteger: floor(sqrt(v)).  unsignedfraction: input v / 2**(IN_BITS-1)
    in [0, 2), output floor(sqrt(value) * 2**(OUT_BITS-1)) -- exact, no CORDIC error."""
    import math as m
    if data_format == "unsignedinteger":
        return np.array([m.isqrt(int(a)) for a in v], dtype=np.int64)
    shift = 2 * (out_bits - 1) - (in_bits - 1)
    return np.array([m.isqrt(int(a) << shift if shift >= 0 else int(a) >> -shift) for a in v], dtype=np.int64)


def stimulus(rng, n):
    """Integer input lanes covering each function's valid input range."""
    one = 2 ** (in_bits - 2)
    lanes = []
    if function == "square_root":
        v = rng.integers(0, 1 << in_bits, n, dtype=np.int64) >> rng.integers(0, in_bits, n)
        return [v]
    for ch in inputs:
        if ch == "xy":
            r = rng.uniform(0, 1, n) * (0.6 if function == "rotate" and not compensate else 0.999)
            t = rng.uniform(-math.pi, math.pi, n)
            lanes += [np.round(r * np.cos(t) * one).astype(np.int64), np.round(r * np.sin(t) * one).astype(np.int64)]
        elif ch == "phase":
            limit = 1.0 if phase_units == "scaled_radians" else math.pi
            if function == "sinh_and_cosh":
                limit = limit / 4
            code = math.floor(limit * 2 ** (in_bits - 3))
            lanes.append(rng.integers(-code, code + 1, n, dtype=np.int64))
    return lanes


def generate(samples, rng):
    lanes = stimulus(rng, samples)
    y = np.column_stack(compute(lanes))
    return dict(x=np.column_stack(lanes).astype(float), y=y.astype(float), ready=np.arange(1, samples + 1))
