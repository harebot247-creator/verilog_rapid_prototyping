"""models/fftx.py against the xfft C model: every architecture, scaling and rounding mode,
fixed and run-time transform length.  Prints mismatching output values per case."""

import math
import sys
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from xfft_cmodel import XFFT  # noqa: E402

SRC = (Path(__file__).resolve().parent.parent / "models" / "fftx.py").read_text()


def model(**params):
    m = types.ModuleType("fftx")
    m.__dict__.update(params)
    exec(SRC, m.__dict__)
    return m


def check(arch, n, scaling, rounding, runtime=False, min_n=None, frames=6):
    nmax = int(math.log2(n))
    m = model(N=n, architecture=arch, scaling=scaling, rounding=rounding, runtime=runtime, inverse=False,
              schedule=None, min_N=min_n or n, in_bits=16, twiddle_bits=16,
              out_bits=16 if scaling != "unscaled" else 17 + nmax)
    f = XFFT(nmax, arch, scaling=int(scaling != "unscaled"), bfp=int(scaling == "bfp"),
             rounding=int(rounding == "convergent"), has_nfft=int(runtime))
    rng = np.random.default_rng(7)
    bad = 0
    for frame in range(frames):
        nf = int(rng.integers(int(math.log2(min_n or n)), nmax + 1)) if runtime else nmax
        forward = bool(rng.integers(0, 2))
        sched = m.safe_schedule(nf, rng) if scaling == "scaled" else None
        size = 1 << nf
        re = rng.integers(-32768, 32768, (1, size))
        im = rng.integers(-32768, 32768, (1, size))
        if frame % 3 == 1:
            re, im = re >> 4, im >> 4
        if frame == 0:
            re[:], im[:] = -32768, -32768
        yr, yi, e = m.transform(re, im, nf, forward, sched)
        cr, ci, be, _ = f(re[0], im[0], nfft=nf, sched=sched, fwd=forward)
        bad += int(np.count_nonzero(yr[0] - cr) + np.count_nonzero(yi[0] - ci))
        bad += int(scaling == "bfp" and int(e[0]) != be)
    return bad


if __name__ == "__main__":
    for arch in ("pipelined", "radix4_burst", "radix2_burst", "radix2_lite"):
        for scaling in ("unscaled", "scaled", "bfp"):
            for rounding in ("truncation", "convergent"):
                sizes = (16, 128, 512) if arch == "radix2_lite" else (64, 128, 2048)
                fixed = [check(arch, n, scaling, rounding) for n in sizes]
                rt = check(arch, 1024 if arch == "radix2_lite" else 4096, scaling, rounding, runtime=True,
                           min_n=64 if arch == "radix4_burst" else 16, frames=10)
                print(f"{arch:13s} {scaling:9s} {rounding:10s} fixed {fixed} runtime {rt}", flush=True)
