"""The xfft v9.1 bit-accurate C model through ctypes (a fitting oracle, not part of any project).

The library ships zipped with Vivado; it is extracted once to _ip/work/cmodel/.
"""

import ctypes as C
import os
import zipfile
from pathlib import Path

import numpy as np

VIVADO = Path(os.environ.get("VIVADO_ROOT", "/home/work/Projects/.xilinx/Vivado/2023.2"))
DEST = Path(__file__).resolve().parent.parent / "work" / "cmodel" / "xfft_v9_1"


def load():
    zip_path = VIVADO / "data/ip/xilinx/xfft_v9_1/cmodel/xfft_v9_1_bitacc_cmodel_lin64.zip"
    if not (DEST / "libIp_xfft_v9_1_bitacc_cmodel.so").exists():
        DEST.mkdir(parents=True, exist_ok=True)
        zipfile.ZipFile(zip_path).extractall(DEST)
    C.CDLL(str(DEST / "libgmp.so.11"), mode=C.RTLD_GLOBAL)          # dependency, same folder
    return C.CDLL(str(DEST / "libIp_xfft_v9_1_bitacc_cmodel.so"))


LIB = load()
GENERICS = "C_NFFT_MAX C_ARCH C_HAS_NFFT C_USE_FLT_PT C_INPUT_WIDTH C_TWIDDLE_WIDTH C_HAS_SCALING C_HAS_BFP C_HAS_ROUNDING"


class Generics(C.Structure):
    _fields_ = [(n, C.c_int) for n in GENERICS.split()]


class Inputs(C.Structure):
    _fields_ = [("nfft", C.c_int), ("xn_re", C.POINTER(C.c_double)), ("xn_re_size", C.c_int),
                ("xn_im", C.POINTER(C.c_double)), ("xn_im_size", C.c_int),
                ("scaling_sch", C.POINTER(C.c_int)), ("scaling_sch_size", C.c_int), ("direction", C.c_int)]


class Outputs(C.Structure):
    _fields_ = [("xk_re", C.POINTER(C.c_double)), ("xk_re_size", C.c_int), ("xk_im", C.POINTER(C.c_double)),
                ("xk_im_size", C.c_int), ("blk_exp", C.c_int), ("overflow", C.c_int)]


LIB.xilinx_ip_xfft_v9_1_create_state.restype = C.c_void_p
LIB.xilinx_ip_xfft_v9_1_create_state.argtypes = [Generics]
LIB.xilinx_ip_xfft_v9_1_bitacc_simulate.argtypes = [C.c_void_p, Inputs, C.POINTER(Outputs)]

ARCH = {"radix4_burst": 1, "radix2_burst": 2, "pipelined": 3, "radix2_lite": 4}


class XFFT:
    """Fixed-point xfft: integer codes in and out (din-bit inputs)."""

    def __init__(self, nfft_max, arch, din=16, tw=16, scaling=0, bfp=0, rounding=0, has_nfft=0):
        self.generics = Generics(nfft_max, ARCH.get(arch, arch), has_nfft, 0, din, tw, scaling, bfp, rounding)
        self.state = LIB.xilinx_ip_xfft_v9_1_create_state(self.generics)
        if not self.state:
            raise ValueError("create_state failed (invalid generics)")
        self.din = din

    def __call__(self, re, im, nfft=None, sched=None, fwd=True):
        """-> (re codes, im codes, block exponent, overflow)."""
        nfft = nfft or self.generics.C_NFFT_MAX
        n = 1 << nfft
        scale = float(1 << (self.din - 1))
        xr = np.asarray(re, float) / scale
        xi = np.asarray(im, float) / scale
        yr, yi = np.zeros(n), np.zeros(n)
        stages = (nfft + 1) // 2 if self.generics.C_ARCH in (1, 3) else nfft
        sch = np.array(sched if sched is not None else [0] * stages, dtype=np.int32)
        dp = C.POINTER(C.c_double)
        inputs = Inputs(nfft, xr.ctypes.data_as(dp), n, xi.ctypes.data_as(dp), n,
                        sch.ctypes.data_as(C.POINTER(C.c_int)), len(sch), 1 if fwd else 0)
        outputs = Outputs(yr.ctypes.data_as(dp), n, yi.ctypes.data_as(dp), n, 0, 0)
        if LIB.xilinx_ip_xfft_v9_1_bitacc_simulate(self.state, inputs, C.byref(outputs)):
            raise ValueError("simulate failed")
        return yr * scale, yi * scale, outputs.blk_exp, outputs.overflow
