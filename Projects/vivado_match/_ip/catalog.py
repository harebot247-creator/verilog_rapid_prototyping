"""Every vivado_match project: one Vivado IP configuration each.

An Entry names the project, the Python model family (models/<family>.py
becomes the project's main.py), the IP and its CONFIG values, the wrapper that
adapts its ports to the harness, and params.yaml (formats plus the model's own
parameters, which must describe the same computation as the CONFIG values).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from wrap import Axis, Ce, Fft

HERE = Path(__file__).resolve().parent


@dataclass
class Entry:
    name: str
    family: str
    vlnv: str
    config: dict
    wrap: object
    params: dict
    files: tuple = ()
    tier: str = "small"     # small (< ~100 lines of RTL), hundreds, thousands
    subs: tuple = ()        # several IP cores in one design: (sub, vlnv, config[, files]) each


def fmt(bits, frac=0, signed=True):
    return {"bits": bits, "frac": frac, "signed": signed}


def byte(width):
    """AXI-Stream fields are padded to whole bytes."""
    return 8 * math.ceil(width / 8)


ENTRIES: list[Entry] = []


def add(*args, **kwargs):
    ENTRIES.append(Entry(*args, **kwargs))


# =================================================================== mult_gen
def mult(name, a, b, *, a_signed=True, b_signed=True, const=None, stages=3, luts=False, out=None):
    high, low = out if out else (a + (b if const is None else const_bits(const)) - 1, 0)
    config = {"PortAWidth": a, "PortAType": "Signed" if a_signed else "Unsigned",
              "OptGoal": "Speed", "PipeStages": stages, "ClockEnable": True,
              "Use_Custom_Output_Width": out is not None, "OutputWidthHigh": high, "OutputWidthLow": low}
    if const is None:
        config.update(PortBWidth=b, PortBType="Signed" if b_signed else "Unsigned",
                      Multiplier_Construction="Use_LUTs" if luts else "Use_Mults")
    else:
        config.update(MultType="Constant_Coefficient_Multiplier", ConstValue=const,
                      CcmImp="Distributed_Memory")
        b, b_signed = const_bits(const), const < 0
    signed = a_signed or b_signed
    in_bits = max(a + (signed and not a_signed), 0 if const is not None else b + (signed and not b_signed))
    inputs = [("A", 0, a)] + ([("B", 1, b)] if const is None else [])
    add(name, "mult", "xilinx.com:ip:mult_gen:12.0", config,
        Ce(inputs, [("P", 0, high - low + 1, 0)], latency=stages),
        {"input": fmt(in_bits, 0, signed), "output": fmt(high - low + 1, 0, signed),
         "a_bits": a, "a_signed": a_signed, "b_bits": b, "b_signed": b_signed,
         "out_high": high, "out_low": low, "b_const": const})


def const_bits(c):
    return c.bit_length() + (1 if c < 0 else 0) if c >= 0 else (-c - 1).bit_length() + 1


mult("mult_s16xs16", 16, 16)
mult("mult_s18xs25", 25, 18, stages=4)
mult("mult_u12xu12_lut", 12, 12, a_signed=False, b_signed=False, luts=True, stages=2)
mult("mult_s32xs32_high", 32, 32, stages=6, out=(63, 32))
mult("mult_s16xu8", 16, 8, b_signed=False, stages=3)
mult("mult_const_s16_m1234", 16, None, const=-1234, stages=2)
mult("mult_const_u10_77", 10, None, a_signed=False, const=77, stages=2)
mult("mult_u16xu16", 16, 16, a_signed=False, b_signed=False, stages=3)


# =================================================================== c_addsub
def addsub(name, bits, mode, *, signed=True, latency=1, const=None, impl="Fabric"):
    out = bits + 1
    config = {"A_Width": bits, "B_Width": bits, "A_Type": "Signed" if signed else "Unsigned",
              "B_Type": "Signed" if signed else "Unsigned", "Add_Mode": mode, "Out_Width": out,
              "Latency": latency, "CE": True, "Implementation": impl}
    inputs = [("A", 0, bits)]
    if const is None:
        inputs.append(("B", 1, bits))
    else:
        config.update(B_Constant=True, B_Value=format(const & ((1 << bits) - 1), f"0{bits}b"))
    add(name, "addsub", "xilinx.com:ip:c_addsub:12.0", config,
        Ce(inputs, [("S", 0, out, 0)], latency=latency),
        {"input": fmt(bits + (not signed), 0, True), "output": fmt(out, 0, signed),
         "bits": bits, "signed": signed, "mode": mode.lower(), "b_const": const})


addsub("addsub_add_s16", 16, "Add")
addsub("addsub_sub_s24", 24, "Subtract", latency=2)
addsub("addsub_add_u32_dsp", 32, "Add", signed=False, latency=2, impl="DSP48")
addsub("addsub_add_const_s12", 12, "Add", const=-1000)


# =================================================================== c_accum
def accum(name, bits, out, mode="Add", *, signed=True):
    config = {"Input_Width": bits, "Output_Width": out, "Input_Type": "Signed" if signed else "Unsigned",
              "Accum_Mode": mode, "Latency": 1, "CE": True, "Bypass": False}
    add(name, "accum", "xilinx.com:ip:c_accum:12.0", config,
        Ce([("B", 0, bits)], [("Q", 0, out, 0)], latency=1, mode="sample"),
        {"input": fmt(bits + (not signed), 0, True), "output": fmt(out, 0, signed),
         "in_bits": bits, "out_bits": out, "signed": signed, "mode": mode.lower()})


accum("accum_s16_out32", 16, 32)
accum("accum_u8_out12_wrap", 8, 12, signed=False)
accum("accum_sub_s16_out24", 16, 24, "Subtract")


# =================================================================== c_counter_binary
def counter(name, bits, inc, final=None):
    config = {"Output_Width": bits, "Increment_Value": format(inc, "x"), "CE": True, "Latency": 1}
    if final is not None:
        config.update(Restrict_Count=True, Final_Count_Value=format(final, "x"))
    add(name, "counter", "xilinx.com:ip:c_counter_binary:12.0", config,
        Ce([], [("Q", 0, bits, 0)], latency=1, mode="sample", gate_lane=0),
        {"input": fmt(1, 0, False), "output": fmt(bits, 0, False),
         "bits": bits, "increment": inc, "final": final})


counter("counter_inc5_w12", 12, 5)
counter("counter_mod100", 7, 1, final=99)


# =================================================================== c_shift_ram
def delay(name, width, depth):
    config = {"Width": width, "Depth": depth, "CE": True, "ShiftRegType": "Fixed_Length"}
    add(name, "delay", "xilinx.com:ip:c_shift_ram:12.0", config,
        Ce([("D", 0, width)], [("Q", 0, width, 0)], latency=1, mode="sample"),
        {"input": fmt(width), "output": fmt(width), "width": width, "depth": depth})


delay("delay_d16_w16", 16, 16)
delay("delay_d100_w8", 8, 100)


# =================================================================== dsp_macro
def dsp(name, instr, a=18, b=18, c=32, d=18, latency=4):
    ports = [p for p in "ABCD" if p in instr.replace("P", "")]
    widths = {"A": a, "B": b, "C": c, "D": d}
    config = {"instruction1": instr, "has_ce": True, "a_width": a, "b_width": b, "c_width": c,
              "d_width": d, "pipeline_options": "Expert", "areg_3": True, "breg_3": True,
              "creg_3": True, "dreg_3": True, "areg_4": True, "breg_4": True, "creg_4": True,
              "mreg_5": True, "creg_5": True, "preg_6": True}
    add(name, "dsp", "xilinx.com:ip:dsp_macro:1.0", config,
        Ce([(p, i, widths[p]) for i, p in enumerate(ports)], [("P", 0, 48, 0)], latency=latency),
        {"input": fmt(max(widths[p] for p in ports)), "output": fmt(48),
         "instruction": instr, "ports": ports, "widths": [widths[p] for p in ports]})


dsp("dsp_a_times_b_plus_c", "A*B+C")
dsp("dsp_c_minus_a_times_b", "C-A*B")
dsp("dsp_preadd_d_plus_a_times_b", "(D+A)*B", a=24, d=24)


# =================================================================== xbip_multadd
add("multadd_s18x18_plus_s40", "multadd", "xilinx.com:ip:xbip_multadd:3.0",
    {"c_a_width": 18, "c_b_width": 18, "c_c_width": 40, "c_a_type": 0, "c_b_type": 0, "c_c_type": 0,
     "c_ab_latency": -1, "c_c_latency": -1, "c_out_high": 47, "c_out_low": 0},
    # C enters the adder one cycle after A*B starts, so it is held back one cycle.
    Ce([("A", 0, 18), ("B", 1, 18), ("C", 2, 40, 1)], [("P", 0, 48, 0)], latency=3,
       consts={"SUBTRACT": 0}),
    {"input": fmt(40), "output": fmt(48), "widths": [18, 18, 40]})


# =================================================================== div_gen
def div(name, a, b, *, algo="Radix2", signed=True, rem=True, frac=None, clocks=1):
    """Radix2/LutMult: (quotient, remainder) or radix-2 (quotient, fraction).
    High_Radix is always fractional: one rounded fixed-point quotient whose
    fraction field is unsigned."""
    fw = b if rem else frac
    config = {"algorithm_type": algo, "dividend_and_quotient_width": a, "divisor_width": b,
              "operand_sign": "Signed" if signed else "Unsigned",
              "remainder_type": "Remainder" if rem else "Fractional",
              "fractional_width": fw, "FlowControl": "Blocking", "OutTready": True, "ARESETN": True,
              "latency_configuration": "Automatic"}
    if algo == "Radix2":
        config["clocks_per_division"] = clocks
    high_radix = algo == "High_Radix"
    out_bits = max(a, fw + high_radix) if signed else max(a, fw)
    add(name, "div", "xilinx.com:ip:div_gen:5.1", config,
        Axis([("s_axis_dividend", 0, a, 0), ("s_axis_divisor", 0, b, 1)],
             # High_Radix packs quotient and fraction into one (a+F)-bit field.
             [(0, fw if high_radix else byte(fw), a), (1, 0, fw, signed and not high_radix)]),
        {"input": fmt(max(a, b) + (not signed), 0, True), "output": fmt(out_bits, 0, signed),
         "dividend_bits": a, "divisor_bits": b, "signed": signed, "algorithm": algo.lower(),
         "remainder": rem, "fractional_bits": fw})


div("div_r2_s16_s16_rem", 16, 16)
div("div_r2_u32_u16_rem", 32, 16, signed=False)
div("div_r2_s16_s12_frac8", 16, 12, rem=False, frac=8)
div("div_r2_s8_s8_serial", 8, 8, clocks=8)
# High_Radix is left out: its quotient is close to round(a*2**F/b) but not
# exactly (24/16: ~6% off by one; 12/12: quotients within ~0.03 LSB of a
# rounding tie go up).  See README.
div("div_r2_u16_u8_frac8", 16, 8, signed=False, rem=False, frac=8)
div("div_r2_s24_s24_rem", 24, 24)
div("div_lut_u8_u8_rem", 8, 8, algo="LutMult", signed=False)


# =================================================================== floating_point
F32 = {"A_Precision_Type": "Single", "Result_Precision_Type": "Single"}
F16 = {"A_Precision_Type": "Half", "Result_Precision_Type": "Half"}


def flt(name, op, prec, *, operands=2, extra=None, in_bits=None, out_bits=None, params=None, result_bits=None):
    width = 32 if prec is F32 else 16
    config = {"Operation_Type": op, **prec, "Flow_Control": "Blocking", "Has_RESULT_TREADY": True,
              "Has_ARESETn": True, "Maximum_Latency": True, **(extra or {})}
    in_bits = in_bits or width
    out_bits = out_bits or width
    channels = ["s_axis_a", "s_axis_b", "s_axis_c"][:operands]
    add(name, "float", "xilinx.com:ip:floating_point:7.1", config,
        Axis([(c, 0, in_bits, i) for i, c in enumerate(channels)], [(0, 0, result_bits or out_bits)],
             out="m_axis_result"),
        {"input": fmt(in_bits, 0, False), "output": fmt(out_bits, 0, False),
         "operation": name.split("_", 1)[1], "width": 16 if name.startswith("f16") else 32, **(params or {})})


flt("f32_add", "Add_Subtract", F32, extra={"Add_Sub_Value": "Add"})
flt("f32_sub", "Add_Subtract", F32, extra={"Add_Sub_Value": "Subtract"})
flt("f32_mul_dsp", "Multiply", F32, extra={"C_Mult_Usage": "Full_Usage"})
flt("f32_mul_lut", "Multiply", F32, extra={"C_Mult_Usage": "No_Usage"})
flt("f32_div", "Divide", F32)
flt("f32_sqrt", "Square_root", F32, operands=1)
flt("f32_fma", "FMA", F32, operands=3, extra={"Add_Sub_Value": "Add", "C_Mult_Usage": "Full_Usage"})
flt("f32_from_s32", "Fixed_to_float", {"A_Precision_Type": "Int32", "Result_Precision_Type": "Single"},
    operands=1, in_bits=32, out_bits=32, params={"int_bits": 32, "frac_bits": 0})
flt("f32_from_q16_16", "Fixed_to_float",
    {"A_Precision_Type": "Custom", "C_A_Exponent_Width": 16, "C_A_Fraction_Width": 16,
     "Result_Precision_Type": "Single"}, operands=1, in_bits=32, out_bits=32, params={"int_bits": 16, "frac_bits": 16})
flt("f32_to_s32", "Float_to_fixed", {"A_Precision_Type": "Single", "Result_Precision_Type": "Int32"},
    operands=1, in_bits=32, out_bits=32, params={"int_bits": 32, "frac_bits": 0})
flt("f32_to_q8_24", "Float_to_fixed",
    {"A_Precision_Type": "Single", "Result_Precision_Type": "Custom", "C_Result_Exponent_Width": 8,
     "C_Result_Fraction_Width": 24}, operands=1, in_bits=32, out_bits=32, params={"int_bits": 8, "frac_bits": 24})
flt("f32_to_f16", "Float_to_float", {"A_Precision_Type": "Single", "Result_Precision_Type": "Half"},
    operands=1, in_bits=32, out_bits=16)
flt("f16_to_f32", "Float_to_float", {"A_Precision_Type": "Half", "Result_Precision_Type": "Single"},
    operands=1, in_bits=16, out_bits=32)
flt("f32_lt", "Compare", F32, extra={"C_Compare_Operation": "Less_Than"}, out_bits=1)
flt("f16_add", "Add_Subtract", F16, extra={"Add_Sub_Value": "Add"})
flt("f16_sub", "Add_Subtract", F16, extra={"Add_Sub_Value": "Subtract"})
flt("f32_gt", "Compare", F32, extra={"C_Compare_Operation": "Greater_Than"}, out_bits=1)
flt("f32_eq", "Compare", F32, extra={"C_Compare_Operation": "Equal"}, out_bits=1)
flt("f32_from_q8_8", "Fixed_to_float",
    {"A_Precision_Type": "Custom", "C_A_Exponent_Width": 8, "C_A_Fraction_Width": 8,
     "Result_Precision_Type": "Single"}, operands=1, in_bits=16, out_bits=32, params={"int_bits": 8, "frac_bits": 8})
flt("f16_mul", "Multiply", F16, extra={"C_Mult_Usage": "Full_Usage"})
flt("f16_div", "Divide", F16)
flt("f16_sqrt", "Square_root", F16, operands=1)


# =================================================================== cordic
CORDIC_OUT = {  # function -> (input channels, output fields)
    "Rotate": (["xy", "phase"], ["x", "y"]),
    "Translate": (["xy"], ["x", "phase"]),
    "Sin_and_Cos": (["phase"], ["cos", "sin"]),
    "Sinh_and_Cosh": (["phase"], ["cosh", "sinh"]),
    "Arc_Tan": (["xy"], ["phase"]),
    "Arc_Tanh": (["xy"], ["phase"]),
    "Square_Root": (["x"], ["x"]),
}


def cordic(name, function, win, wout, *, rnd="Truncate", comp="No_Scale_Compensation", phase="Radians",
           arch="Parallel", data_format="UnsignedFraction", coarse=True):
    ins, outs = CORDIC_OUT[function]
    config = {"Functional_Selection": function, "Input_Width": win, "Output_Width": wout,
              "Round_Mode": rnd, "Architectural_Configuration": arch, "Phase_Format": phase,
              "Coarse_Rotation": coarse, "flow_control": "Blocking", "out_tready": True, "ARESETN": True}
    if function in ("Rotate", "Translate"):
        config["Compensation_Scaling"] = comp
    if function == "Square_Root":
        config["Data_Format"] = data_format
        config.pop("Phase_Format")
        config.pop("Coarse_Rotation")
    fields, lane = [], 0
    for ch in ins:
        if ch == "xy":
            fields += [("s_axis_cartesian", 0, win, lane), ("s_axis_cartesian", byte(win), win, lane + 1)]
            lane += 2
        elif ch == "x":
            fields.append(("s_axis_cartesian", 0, win, lane))
            lane += 1
        else:
            fields.append(("s_axis_phase", 0, win, lane))
            lane += 1
    out_w = wout if function != "Square_Root" else None
    if function == "Square_Root":
        out_w = wout
    unsigned = function == "Square_Root"
    outputs = [(i, byte(out_w) * i, out_w, not unsigned) for i in range(len(outs))]
    add(name, "cordic", "xilinx.com:ip:cordic:6.0", config,
        Axis(fields, outputs),
        {"input": fmt(win + unsigned, 0, True), "output": fmt(out_w + unsigned, 0, True),
         "function": function.lower(), "in_bits": win, "out_bits": out_w, "round": rnd.lower(),
         "compensate": comp != "No_Scale_Compensation", "phase_units": phase.lower(),
         "data_format": data_format.lower() if unsigned else None, "inputs": ins, "outputs": outs})


cordic("cordic_sincos_16", "Sin_and_Cos", 16, 16)
cordic("cordic_sincos_12_round", "Sin_and_Cos", 12, 12, rnd="Round_Pos_Neg_Inf")
cordic("cordic_sincos_24", "Sin_and_Cos", 24, 24)
cordic("cordic_sincos_16_scaled", "Sin_and_Cos", 16, 16, phase="Scaled_Radians")
cordic("cordic_sincos_16_serial", "Sin_and_Cos", 16, 16, arch="Word_Serial")
cordic("cordic_translate_16_comp", "Translate", 16, 16, comp="LUT_based")
cordic("cordic_translate_20_round", "Translate", 20, 20, comp="LUT_based", rnd="Round_Pos_Inf")
cordic("cordic_atan_16", "Arc_Tan", 16, 16)
# Nearest_Even in the vectoring modes resolves some exact ties differently from
# any rule found (see README); the 24-bit arctangent is measured truncated.
cordic("cordic_atan_24", "Arc_Tan", 24, 24)
# Rotate (vector input, ~85% of outputs matched), Sinh_and_Cosh (~80%) and
# Arc_Tanh were not modelled bit-exactly and are left out (see README).
# Also measured and left out: sin/cos at 10 bits (4083/4096 samples exact) and
# 20 bits Round_Pos_Inf (4029/4096), translate at 24 bits (magnitude exact,
# phase 4026/4096): the +pi/2 constant's rounding there differs from the rule
# that fits 12/16/24 bits.
cordic("cordic_atan_12_round", "Arc_Tan", 12, 12, rnd="Round_Pos_Neg_Inf")
cordic("cordic_sqrt_frac16", "Square_Root", 16, 16)
cordic("cordic_sqrt_int32", "Square_Root", 32, 17, data_format="UnsignedInteger")


# =================================================================== fir_compiler
def lowpass(taps, cutoff, bits, kind="sym"):
    n = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * cutoff * n) * np.hamming(taps)
    if kind == "hilbert":
        h = np.where(n % 2 == 1, 2 / (np.pi * np.where(n == 0, 1, n)), 0) * np.hamming(taps)
    if kind == "halfband":
        h = np.sinc(n / 2) * np.hamming(taps)
        h[(n != 0) & (n % 2 == 0)] = 0
    h = h / np.max(np.abs(h)) * ((1 << (bits - 1)) - 1)
    return [int(v) for v in np.round(h)]


def random_coefs(taps, bits, seed):
    rng = np.random.default_rng(seed)
    return [int(v) for v in rng.integers(-(1 << (bits - 1)), 1 << (bits - 1), taps)]


def fir(name, coefs, *, din=16, cw=16, ftype="Single_Rate", dec=1, interp=1, rounding="Full_Precision",
        out=None, channels=1, hilbert=False, phase=None):
    """phase: which input of each block of `dec` the decimated output lines up
    with (measured from the core: D-1 for D = 2 and 4, 1 for D = 3)."""
    config = {"CoefficientVector": ",".join(map(str, coefs)), "Coefficient_Width": cw,
              "Coefficient_Sets": 1, "Quantization": "Integer_Coefficients", "Coefficient_Sign": "Signed",
              "Data_Width": din, "Filter_Type": ftype, "Decimation_Rate": dec, "Interpolation_Rate": interp,
              "Output_Rounding_Mode": rounding, "Number_Channels": channels, "M_DATA_Has_TREADY": True,
              "Has_ARESETn": True, "RateSpecification": "Input_Sample_Period", "SamplePeriod": 1,
              "Clock_Frequency": 100, "Sample_Frequency": 100}
    if channels > 1 or dec > 1:
        config["SamplePeriod"] = 1
    if out is not None:
        config["Output_Width"] = out
    # The core's full precision: enough bits for the worst-case sum of the largest
    # polyphase branch (the whole filter unless interpolating).
    branch = max(sum(abs(c) for c in coefs[k::interp]) for k in range(interp))
    full = math.ceil(math.log2(branch * 2 ** (din - 1))) + 1
    width = out or full
    # An interpolator clocked at one input per cycle emits all `interp` outputs
    # of a sample in one beat, earliest in the low field.
    fields = [(j, j * byte(width), width) for j in range(interp)]
    add(name, "fir", "xilinx.com:ip:fir_compiler:7.2", config,
        Axis([("s_axis_data", 0, din, 0)], fields, out="m_axis_data"),
        {"input": fmt(din, din - 1), "output": fmt(width, din - 1 + cw - 1 - (full - width)),
         "coefficients": coefs, "coef_bits": cw, "data_bits": din, "decimation": dec, "interpolation": interp,
         "rounding": rounding.lower(), "full_bits": full, "out_bits": width, "channels": channels,
         "decimation_phase": (dec - 1 if phase is None else phase) if dec > 1 else 0,
         "hilbert": hilbert})


LP21 = lowpass(21, 0.2, 16)
fir("fir_lp21_full", LP21)
fir("fir_rand32_c12", random_coefs(32, 12, 1), cw=12)
fir("fir_lp21_trunc16", LP21, rounding="Truncate_LSBs", out=16)
fir("fir_lp21_round16_inf", LP21, rounding="Symmetric_Rounding_to_Infinity", out=16)
fir("fir_lp21_round16_even", LP21, rounding="Convergent_Rounding_to_Even", out=16)
fir("fir_lp63_d12_c18", lowpass(63, 0.1, 18), din=12, cw=18)
fir("fir_halfband_dec2_23", lowpass(23, 0, 16, "halfband"), ftype="Decimation", dec=2)
fir("fir_dec2_32", lowpass(32, 0.2, 16), ftype="Decimation", dec=2)
fir("fir_dec4_48", lowpass(48, 0.1, 16), ftype="Decimation", dec=4)
fir("fir_interp2_32", lowpass(32, 0.2, 16), ftype="Interpolation", interp=2)
fir("fir_interp4_48", lowpass(48, 0.1, 16), ftype="Interpolation", interp=4)
fir("fir_2ch_lp21", LP21, channels=2)
fir("fir_dec3_33", lowpass(33, 0.15, 16), ftype="Decimation", dec=3, phase=1)
fir("fir_lp15_trunc12", lowpass(15, 0.25, 14), cw=14, rounding="Truncate_LSBs", out=12)


# =================================================================== cic_compiler
def cic(name, kind, rate, stages, delay=1, din=16):
    growth = math.ceil(stages * math.log2(rate * delay) - (math.log2(rate) if kind == "Interpolation" else 0))
    dout = din + growth
    config = {"Filter_Type": kind, "Fixed_Or_Initial_Rate": rate, "Number_Of_Stages": stages,
              "Differential_Delay": delay, "Input_Data_Width": din, "Quantization": "Full_Precision",
              "Output_Data_Width": dout, "HAS_DOUT_TREADY": True, "HAS_ARESETN": True,
              "Sample_Rate_Changes": "Fixed", "RateSpecification": "Sample_Period",
              "SamplePeriod": 1 if kind == "Decimation" else rate, "Clock_Frequency": 100}
    # Clock cycles per *input* sample: a decimator takes one every cycle, an
    # interpolator (one output per cycle) one every RATE cycles.
    add(name, "cic", "xilinx.com:ip:cic_compiler:4.0", config,
        Axis([("s_axis_data", 0, din, 0)], [(0, 0, dout)], out="m_axis_data"),
        {"input": fmt(din, din - 1), "output": fmt(dout, din - 1), "kind": kind.lower(), "rate": rate, "data_bits": din,
         "stages": stages, "delay": delay, "out_bits": dout})


cic("cic_dec8_n3", "Decimation", 8, 3)
cic("cic_dec16_n4_m2", "Decimation", 16, 4, delay=2)
cic("cic_dec5_n5", "Decimation", 5, 5)
cic("cic_int8_n3", "Interpolation", 8, 3)
cic("cic_int4_n4", "Interpolation", 4, 4)
cic("cic_dec32_n2", "Decimation", 32, 2)


# =================================================================== dds_compiler
def dds(name, phase_bits, out_bits, *, outputs="Sine_and_Cosine", shaping="None", streaming=False,
        amplitude="Full_Range"):
    config = {"Parameter_Entry": "Hardware_Parameters", "Phase_Width": phase_bits, "Output_Width": out_bits,
              "Output_Selection": outputs, "Noise_Shaping": shaping, "Amplitude_Mode": amplitude,
              "Has_TREADY": True, "Has_ARESETn": True, "Has_Phase_Out": False,
              "DATA_Has_TLAST": "Not_Required", "Latency_Configuration": "Auto"}
    if streaming:
        config.update(PartsPresent="Phase_Generator_and_SIN_COS_LUT", Phase_Increment="Streaming",
                      Phase_offset="None")
    else:
        config.update(PartsPresent="SIN_COS_LUT_only")
    lanes = ["cos", "sin"] if outputs == "Sine_and_Cosine" else ["sin"]
    add(name, "dds", "xilinx.com:ip:dds_compiler:6.0", config,
        Axis([("s_axis_phase", 0, phase_bits, 0)], [(i, byte(out_bits) * i, out_bits) for i in range(len(lanes))],
             out="m_axis_data"),
        {"input": fmt(phase_bits + 1, phase_bits, True), "output": fmt(out_bits, out_bits - 1),
         "phase_bits": phase_bits, "out_bits": out_bits, "outputs": lanes, "noise_shaping": shaping.lower(),
         "accumulate": streaming, "amplitude": amplitude.lower()})


dds("dds_lut_p10_o12", 10, 12)
dds("dds_lut_p12_o16", 12, 16)
dds("dds_lut_p8_o8_sine", 8, 8, outputs="Sine")
# Left out (see README): the Taylor-series-corrected LUT (best model 4030/4096
# exact) and the phase-accumulating NCO, whose output advances every clock
# rather than once per input sample, so it is not a function of the stream.


# =================================================================== xfft
def fft(name, n, arch, *, scaled=False, inverse=False, din=16, tw=16, order="natural_order", rounding="truncation"):
    stages = int(math.log2(n))
    dout = din if scaled else din + stages + 1
    config = {"transform_length": n, "implementation_options": arch, "input_width": din,
              "phase_factor_width": tw, "scaling_options": "scaled" if scaled else "unscaled",
              "output_ordering": order, "rounding_modes": rounding, "aresetn": True,
              "throttle_scheme": "nonrealtime", "target_clock_frequency": 100}
    # Config packet: FWD_INV in bit 0, then the scaling schedule (2 bits per radix-4 stage).
    schedule = 0
    if scaled:
        pairs = math.ceil(stages / 2) if arch != "pipelined_streaming_io" or True else 0
        schedule = int("10" * pairs, 2) if stages % 2 == 0 else int("01" + "10" * (pairs - 1), 2)
    value = (0 if inverse else 1) | (schedule << 1)
    add(name, "fft", "xilinx.com:ip:xfft:9.1", config,
        Axis([("s_axis_data", 0, din, 0), ("s_axis_data", byte(din), din, 1)],
             [(0, 0, dout), (1, byte(dout), dout)], out="m_axis_data",
             config=[("s_axis_config", value)], tlast={"s_axis_data": n}),
        {"input": fmt(din, din - 1), "output": fmt(dout, din - 1 - (stages if scaled else 0)), "N": n,
         "architecture": arch, "inverse": inverse, "scaled": scaled, "schedule": schedule,
         "in_bits": din, "twiddle_bits": tw, "out_bits": dout, "rounding": rounding,
         "sim_samples": max(4096, 4 * n)})


fft("fft16_pipe", 16, "pipelined_streaming_io")
fft("fft64_pipe", 64, "pipelined_streaming_io")
fft("ifft64_pipe", 64, "pipelined_streaming_io", inverse=True)
fft("fft256_pipe", 256, "pipelined_streaming_io")
fft("fft1024_pipe", 1024, "pipelined_streaming_io")
fft("ifft16_pipe", 16, "pipelined_streaming_io", inverse=True)
# The burst architectures (radix_4_burst_io, radix_2_lite_burst_io) use other
# datapaths and were not modelled; see README.


# =================================================================== cmpy
def cmpy(name, a, b, *, out=None, goal="Resources", mult="Use_Mults"):
    full = a + b + 1
    width = out or full
    config = {"APortWidth": a, "BPortWidth": b, "OutputWidth": width, "OptimizeGoal": goal,
              "MultType": mult, "FlowControl": "Blocking", "ARESETN": True, "RoundMode": "Truncate"}
    add(name, "cmpy", "xilinx.com:ip:cmpy:6.0", config,
        Axis([("s_axis_a", 0, a, 0), ("s_axis_a", byte(a), a, 1),
              ("s_axis_b", 0, b, 2), ("s_axis_b", byte(b), b, 3)],
             [(0, 0, width), (1, byte(width), width)]),
        {"input": fmt(max(a, b), max(a, b) - 1), "output": fmt(width, max(a, b) - 1 + min(a, b) - 1 - (full - width)),
         "a_bits": a, "b_bits": b, "out_bits": width, "full_bits": full})


cmpy("cmpy_16x16_full", 16, 16)
cmpy("cmpy_18x18_perf", 18, 18, goal="Performance")
cmpy("cmpy_16x16_trunc16", 16, 16, out=16)
cmpy("cmpy_12x12_luts", 12, 12, mult="Use_LUTs")
cmpy("cmpy_16x18_full", 16, 18)


# =================================================================== ecc
# (code, data bits) -> check-bit parity masks.  Read off the generated encoders:
# their first DATA_BITS inputs are one-hot words, so each output is one column
# of the code; every random word then fits the same linear map.
ECC_MASKS = {
    ("Hamming", 16): [0x5cb7, 0xad5b, 0x366d, 0xc78e, 0x07f0, 0xf800],
    ("Hamming", 32): [0x2da65cb7, 0x56aaad5b, 0x9b33366d, 0xe3c3c78e, 0x03fc07f0, 0x03fff800, 0xfc000000],
    ("Hsiao", 32): [0x69a46910, 0xd5525488, 0xb2c93244, 0x8e388e22, 0x7e0781e1, 0x01ff801f, 0x00007fff],
}


def ecc(name, mode, kind, data):
    chk = math.ceil(math.log2(data + math.ceil(math.log2(data)) + 1)) + 1
    config = {"C_ECC_MODE": mode, "C_ECC_TYPE": kind, "C_DATA_WIDTH": data, "C_CHK_BIT_WIDTH": chk,
              "C_REG_INPUT": True, "C_REG_OUTPUT": True, "C_USE_CLK_ENABLE": True}
    if mode == "Encoder":
        wrap = Ce([("ecc_data_in", 0, data)], [("ecc_data_out", 0, data, 0), ("ecc_chkbits_out", 0, chk, 1)],
                  latency=2, ce="ecc_clken")
        out = data
    else:
        wrap = Ce([("ecc_data_in", 0, data), ("ecc_chkbits_in", 1, chk)],
                  [("ecc_data_out", 0, data, 0), ("ecc_sbit_err", 0, 1, 1), ("ecc_dbit_err", 0, 1, 2)],
                  latency=2, ce="ecc_clken", consts={"ecc_correct_n": 0})
        out = data
    add(name, "ecc", "xilinx.com:ip:ecc:2.0", config, wrap,
        {"input": fmt(data, 0, False), "output": fmt(out, 0, False), "mode": mode.lower(), "code": kind.lower(),
         "data_bits": data, "check_bits": chk, "check_masks": ECC_MASKS.get((kind, data), [0] * chk)})


ecc("ecc_hamming_enc16", "Encoder", "Hamming", 16)
ecc("ecc_hamming_enc32", "Encoder", "Hamming", 32)
ecc("ecc_hsiao_enc32", "Encoder", "Hsiao", 32)
ecc("ecc_hamming_dec32", "Decoder", "Hamming", 32)
ecc("ecc_hsiao_dec32", "Decoder", "Hsiao", 32)


# =================================================================== convolution encoder
def conv(name, k, polys):
    config = {"Constraint_Length": k, "Output_Rate": len(polys), "TREADY": True,
              "Convolution_Code_Radix": "Binary"}
    for i, p in enumerate(polys):
        config[f"Convolution_Code{i}"] = format(p, f"0{k}b")
    add(name, "conv", "xilinx.com:ip:convolution:9.0", config,
        Axis([("s_axis_data", 0, 1, 0)], [(i, i, 1) for i in range(len(polys))], out="m_axis_data"),
        {"input": fmt(1, 0, False), "output": fmt(1, 0, False), "constraint_length": k, "polynomials": polys})


conv("conv_k7_r12", 7, [0o171, 0o133])
conv("conv_k9_r13", 9, [0o557, 0o663, 0o711])
conv("conv_k5_r12", 5, [0o23, 0o35])
conv("conv_k3_r12", 3, [0o7, 0o5])


# =================================================================== axis_subset_converter
def subset(name, nbytes, remap, perm):
    config = {"S_TDATA_NUM_BYTES": nbytes, "M_TDATA_NUM_BYTES": nbytes, "TDATA_REMAP": remap}
    add(name, "remap", "xilinx.com:ip:axis_subset_converter:1.1", config,
        Axis([("s_axis", 0, 8 * nbytes, 0)], [(0, 0, 8 * nbytes)], out="m_axis"),
        {"input": fmt(8 * nbytes, 0, False), "output": fmt(8 * nbytes, 0, False), "bits": 8 * nbytes,
         "permutation": perm})


# TDATA_REMAP is a Verilog concatenation, most significant part first; the
# model's permutation says which input bit lands in each output bit (LSB first).
subset("remap_byteswap32", 4, "tdata[7:0],tdata[15:8],tdata[23:16],tdata[31:24]",
       [(3 - i // 8) * 8 + i % 8 for i in range(32)])
subset("remap_bitrev16", 2, ",".join(f"tdata[{i}:{i}]" for i in range(16)), [15 - i for i in range(16)])


# =================================================================== ROMs
def write_coe(filename, values, radix=16, width=16):
    digits = math.ceil(width / 4)
    body = ",\n".join(format(v & ((1 << width) - 1), f"0{digits}x") for v in values)
    (HERE / "coe").mkdir(exist_ok=True)
    (HERE / "coe" / filename).write_text(f"memory_initialization_radix={radix};\n"
                                          f"memory_initialization_vector=\n{body};\n")


def rom(name, kind, depth, width, values, signed=True):
    coe = f"{name}.coe"
    write_coe(coe, values, width=width)
    abits = (depth - 1).bit_length()
    if kind == "dist":
        config = {"memory_type": "rom", "depth": depth, "data_width": width,
                  "coefficient_file": str(HERE / "coe" / coe),
                  "output_options": "registered", "single_port_output_clock_enable": True}
        # The ROM keeps only its output register (no input register / i_ce).
        wrap = Ce([("a", 0, abits)], [("qspo", 0, width, 0)], latency=1, ce="qspo_ce")
        vlnv = "xilinx.com:ip:dist_mem_gen:8.0"
    else:
        config = {"Memory_Type": "Single_Port_ROM", "Write_Depth_A": depth, "Write_Width_A": width,
                  "Read_Width_A": width, "Load_Init_File": True, "Coe_File": str(HERE / "coe" / coe),
                  "Enable_A": "Use_ENA_Pin",
                  "Register_PortA_Output_of_Memory_Primitives": True, "Use_REGCEA_Pin": True}
        wrap = Ce([("addra", 0, abits)], [("douta", 0, width, 0)], latency=2, ce="ena", extra_ce=["regcea"])
        vlnv = "xilinx.com:ip:blk_mem_gen:8.4"
    add(name, "rom", vlnv, config, wrap,
        {"input": fmt(abits, 0, False), "output": fmt(width, 0, signed), "table": [int(v) for v in values],
         "address_bits": abits}, files=(coe,))


rom("rom_dist_sine256x16", "dist", 256, 16,
    [int(round(32767 * math.sin(2 * math.pi * i / 256))) for i in range(256)])
rom("rom_dist_rand64x8", "dist", 64, 8, [int(v) for v in np.random.default_rng(7).integers(-128, 128, 64)])
rom("rom_bram_log1024x18", "bram", 1024, 18,
    [int(round(math.log2(1 + i / 1024) * (1 << 17))) - (1 << 17) // 2 for i in range(1024)])


# =================================================================== larger designs
# Everything below is sized for hand-written RTL in the hundreds ("hundreds")
# or low thousands ("thousands") of lines; see README.

# ------------------------------------------------------------------- xfft, all architectures
FFT_ARCH = {"pipelined": "pipelined_streaming_io", "radix4_burst": "radix_4_burst_io",
            "radix2_burst": "radix_2_burst_io", "radix2_lite": "radix_2_lite_burst_io"}


def fftx(name, n, arch, scaling, rounding="truncation", *, runtime=False, inverse=False, schedule=None,
         min_n=None, tier="hundreds"):
    stages = int(math.log2(n))
    dout = 16 + stages + 1 if scaling == "unscaled" else 16
    config = {"transform_length": n, "implementation_options": FFT_ARCH[arch], "input_width": 16,
              "phase_factor_width": 16,
              "scaling_options": {"unscaled": "unscaled", "scaled": "scaled", "bfp": "block_floating_point"}[scaling],
              "rounding_modes": {"truncation": "truncation", "convergent": "convergent_rounding"}[rounding],
              "output_ordering": "natural_order", "run_time_configurable_transform_length": runtime,
              "aresetn": True, "throttle_scheme": "nonrealtime", "target_clock_frequency": 100}
    sched_bits = 0
    if scaling == "scaled" and not runtime:
        sched_bits = sum(v << (2 * i) for i, v in enumerate(schedule))
    add(name, "fftx", "xilinx.com:ip:xfft:9.1", config,
        Fft(runtime=runtime, forward=not inverse, schedule=sched_bits, bfp=scaling == "bfp", out_bits=dout,
            n=n),
        {"input": fmt(16, 0), "output": fmt(dout, 0), "N": n, "architecture": arch, "scaling": scaling,
         "rounding": rounding, "runtime": runtime, "inverse": inverse, "schedule": schedule,
         "min_N": min_n or n, "in_bits": 16, "twiddle_bits": 16, "out_bits": dout,
         "sim_samples": max(4096, 3 * n)}, tier=tier)


fftx("fft1024_r4burst_scaled_conv", 1024, "radix4_burst", "scaled", "convergent", schedule=[3, 2, 2, 2, 2])
fftx("fft512_r2burst_bfp", 512, "radix2_burst", "bfp")
fftx("fft256_r2lite", 256, "radix2_lite", "unscaled")
fftx("fft2048_pipe_scaled_conv", 2048, "pipelined", "scaled", "convergent", schedule=[3, 2, 2, 2, 2, 1])
fftx("fft4096_pipe_bfp_conv", 4096, "pipelined", "bfp", "convergent")
fftx("ifft128_r4burst_bfp", 128, "radix4_burst", "bfp", inverse=True)
fftx("fft_rt_pipe_scaled_conv", 4096, "pipelined", "scaled", "convergent", runtime=True, min_n=16,
     tier="thousands")
fftx("fft_rt_r4burst_bfp", 4096, "radix4_burst", "bfp", runtime=True, min_n=64, tier="thousands")
fftx("fft_rt_pipe_bfp", 4096, "pipelined", "bfp", runtime=True, min_n=16, tier="thousands")
fftx("fft_rt_r2burst_bfp_conv", 2048, "radix2_burst", "bfp", "convergent", runtime=True, min_n=16,
     tier="thousands")
fftx("fft_rt_r2lite_unscaled", 1024, "radix2_lite", "unscaled", runtime=True, min_n=8, tier="thousands")


# ------------------------------------------------------------------- floating_point, binary64
F64 = {"A_Precision_Type": "Double", "Result_Precision_Type": "Double"}


def f64(name, op, operands=2, extra=None):
    config = {"Operation_Type": op, **F64, "Flow_Control": "Blocking", "Has_RESULT_TREADY": True,
              "Has_ARESETn": True, "Maximum_Latency": True, **(extra or {})}
    channels = ["s_axis_a", "s_axis_b", "s_axis_c"][:operands]
    inputs = [(c, 32 * half, 32, 2 * i + half) for i, c in enumerate(channels) for half in (0, 1)]
    add(name, "float64", "xilinx.com:ip:floating_point:7.1", config,
        Axis(inputs, [(0, 0, 32), (1, 32, 32)], out="m_axis_result"),
        {"input": fmt(32, 0, False), "output": fmt(32, 0, False), "operation": name.split("_", 1)[1]},
        tier="hundreds")


f64("f64_add", "Add_Subtract", extra={"Add_Sub_Value": "Add"})
f64("f64_sub", "Add_Subtract", extra={"Add_Sub_Value": "Subtract"})
f64("f64_mul", "Multiply", extra={"C_Mult_Usage": "Full_Usage"})
f64("f64_div", "Divide")
f64("f64_sqrt", "Square_root", operands=1)
f64("f64_fma", "FMA", operands=3, extra={"Add_Sub_Value": "Add", "C_Mult_Usage": "Full_Usage"})


# =================================================================== multi-core designs
# Several IP cores connected by AXI-Stream in the wrapper (chains.py); the
# Python model is the composition of the cores' exact behaviour.
from chains import Chain, config_once, counter, fork, inst, xfft_tail  # noqa: E402

XFFT = "xilinx.com:ip:xfft:9.1"
CMPY = "xilinx.com:ip:cmpy:6.0"


def xfft_config(n, scaling="scaled", rounding="truncation", arch="pipelined", **extra):
    return {"transform_length": n, "implementation_options": FFT_ARCH[arch], "input_width": 16,
            "phase_factor_width": 16, "scaling_options": scaling, "rounding_modes": rounding,
            "output_ordering": "natural_order", "aresetn": True, "throttle_scheme": "nonrealtime",
            "target_clock_frequency": 100, **extra}


def cmpy_config(a=16, b=16, out=16):
    return {"APortWidth": a, "BPortWidth": b, "OutputWidth": out, "OptimizeGoal": "Resources",
            "MultType": "Use_Mults", "FlowControl": "Blocking", "ARESETN": True, "RoundMode": "Truncate"}


def sched_word(forward, sched):
    return int(forward) | (sum(v << (2 * i) for i, v in enumerate(sched)) << 1)


def fastconv_body(n, fsched, isched):
    def body(ip, ports, entry):
        F, M = ports["fft"], ports["cmpy"]
        w = F["s_axis_config_tdata"][1]
        t = ""
        cfg = {}
        for tag, word in (("fx", sched_word(True, fsched)), ("fh", sched_word(True, fsched)),
                          ("fi", sched_word(False, isched))):
            text, conn = config_once(tag, word, w)
            t += text
            cfg[tag] = conn
        t += "  wire cfg_all = fx_cfg_done && fh_cfg_done && fi_cfg_done;\n"
        t += fork("in", 2, "s_axis_tvalid && cfg_all")
        t += "  assign s_axis_tready = cfg_all && in_take;\n"
        t += counter("fx", n, "in_hs[0]") + counter("fh", n, "in_hs[1]")
        t += ("  wire [31:0] fx_dout, fh_dout, mul_dout, fi_dout;\n"
              "  wire fx_valid, fx_ready, fh_valid, fh_ready, mul_valid, mul_ready;\n")
        t += counter("fi", n, "mul_valid && mul_ready")
        mod = f"{ip}_fft"
        t += inst(mod, F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg["fx"],
            "s_axis_data_tdata": "s_axis_tdata[31:0]", "s_axis_data_tvalid": "in_valid[0]",
            "s_axis_data_tready": "in_ready[0]", "s_axis_data_tlast": "fx_last",
            "m_axis_data_tdata": "fx_dout", "m_axis_data_tvalid": "fx_valid", "m_axis_data_tready": "fx_ready"}, F), "u_fx")
        t += inst(mod, F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg["fh"],
            "s_axis_data_tdata": "s_axis_tdata[63:32]", "s_axis_data_tvalid": "in_valid[1]",
            "s_axis_data_tready": "in_ready[1]", "s_axis_data_tlast": "fh_last",
            "m_axis_data_tdata": "fh_dout", "m_axis_data_tvalid": "fh_valid", "m_axis_data_tready": "fh_ready"}, F), "u_fh")
        t += inst(f"{ip}_cmpy", M, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_a_tdata": "fx_dout", "s_axis_a_tvalid": "fx_valid", "s_axis_a_tready": "fx_ready",
            "s_axis_b_tdata": "fh_dout", "s_axis_b_tvalid": "fh_valid", "s_axis_b_tready": "fh_ready",
            "m_axis_dout_tdata": "mul_dout", "m_axis_dout_tvalid": "mul_valid", "m_axis_dout_tready": "mul_ready"}, "u_mul")
        t += inst(mod, F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg["fi"],
            "s_axis_data_tdata": "mul_dout", "s_axis_data_tvalid": "mul_valid",
            "s_axis_data_tready": "mul_ready", "s_axis_data_tlast": "fi_last",
            "m_axis_data_tdata": "fi_dout", "m_axis_data_tvalid": "m_axis_tvalid",
            "m_axis_data_tready": "m_axis_tready"}, F), "u_fi")
        t += "  assign m_axis_tdata = fi_dout;\n"
        return t
    return body


def fastconv(name, n, fsched, isched):
    subs = (("fft", XFFT, xfft_config(n)), ("cmpy", CMPY, cmpy_config()))
    add(name, "fastconv", "xilinx.com:chain:fft+cmpy+ifft:1", {},
        Chain(fastconv_body(n, fsched, isched), in_lanes=4, in_bits=16, out_lanes=2, out_bits=16),
        {"input": fmt(16, 0), "output": fmt(16, 0), "N": n, "forward_schedule": fsched,
         "inverse_schedule": isched, "product_shift": 17}, tier="thousands", subs=subs)


fastconv("fastconv256", 256, [3, 2, 2, 2], [2, 2, 2, 2])


def fft_polar_body(n, sched):
    def body(ip, ports, entry):
        F, C = ports["fft"], ports["cordic"]
        text, cfg = config_once("f", sched_word(True, sched), F["s_axis_config_tdata"][1])
        t = text + counter("in", n, "s_axis_tvalid && s_axis_tready")
        t += "  wire [31:0] f_dout, c_dout;\n  wire f_valid, f_ready, f_rdy;\n"
        t += "  assign s_axis_tready = f_cfg_done && f_rdy;\n"
        t += inst(f"{ip}_fft", F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg,
            "s_axis_data_tdata": "s_axis_tdata", "s_axis_data_tvalid": "s_axis_tvalid && f_cfg_done",
            "s_axis_data_tready": "f_rdy", "s_axis_data_tlast": "in_last",
            "m_axis_data_tdata": "f_dout", "m_axis_data_tvalid": "f_valid", "m_axis_data_tready": "f_ready"}, F), "u_fft")
        t += inst(f"{ip}_cordic", C, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_cartesian_tdata": "f_dout", "s_axis_cartesian_tvalid": "f_valid",
            "s_axis_cartesian_tready": "f_ready", "m_axis_dout_tdata": "c_dout",
            "m_axis_dout_tvalid": "m_axis_tvalid", "m_axis_dout_tready": "m_axis_tready"}, "u_cordic")
        t += "  assign m_axis_tdata = c_dout;\n"
        return t
    return body


def fft_polar(name, n, sched):
    cordic_cfg = {"Functional_Selection": "Translate", "Input_Width": 16, "Output_Width": 16,
                  "Round_Mode": "Truncate", "Architectural_Configuration": "Parallel", "Phase_Format": "Radians",
                  "Coarse_Rotation": True, "flow_control": "Blocking", "out_tready": True, "ARESETN": True,
                  "Compensation_Scaling": "LUT_based"}
    subs = (("fft", XFFT, xfft_config(n, rounding="convergent_rounding")), ("cordic", "xilinx.com:ip:cordic:6.0", cordic_cfg))
    add(name, "fft_polar", "xilinx.com:chain:fft+cordic:1", {},
        Chain(fft_polar_body(n, sched), in_lanes=2, in_bits=16, out_lanes=2, out_bits=16),
        {"input": fmt(16, 0), "output": fmt(16, 0), "N": n, "schedule": sched}, tier="thousands", subs=subs)


fft_polar("fft_polar1024", 1024, [3, 3, 2, 2, 2])


def join2(tag, a, b):
    """Two streams into one beat: {tag}_valid, and the ready of each side."""
    return (f"  wire {tag}_valid = {a}_valid && {b}_valid;\n"
            f"  assign {a}_ready = {tag}_ready && {b}_valid;\n"
            f"  assign {b}_ready = {tag}_ready && {a}_valid;\n")


def dds_osc_config(phase_bits, pinc):
    return {"PartsPresent": "Phase_Generator_and_SIN_COS_LUT", "Phase_Increment": "Fixed",
            "PINC1": format(pinc, f"0{phase_bits}b"), "Phase_offset": "None",
            "Parameter_Entry": "Hardware_Parameters", "Phase_Width": phase_bits, "Output_Width": 16,
            "Output_Selection": "Sine_and_Cosine", "Noise_Shaping": "None", "Amplitude_Mode": "Full_Range",
            "Has_TREADY": True, "Has_ARESETn": True, "Has_Phase_Out": False, "DATA_Has_TLAST": "Not_Required",
            "Latency_Configuration": "Auto"}


def cic_dec_config(rate, stages, din):
    dout = din + math.ceil(stages * math.log2(rate))
    return {"Filter_Type": "Decimation", "Fixed_Or_Initial_Rate": rate, "Number_Of_Stages": stages,
            "Differential_Delay": 1, "Input_Data_Width": din, "Quantization": "Full_Precision",
            "Output_Data_Width": dout, "HAS_DOUT_TREADY": True, "HAS_ARESETN": True,
            "Sample_Rate_Changes": "Fixed", "RateSpecification": "Sample_Period", "SamplePeriod": 1,
            "Clock_Frequency": 100}, dout


def fir2_config(coefs, din, dout, *, ftype="Decimation", dec=2, interp=1, period=1):
    return {"CoefficientVector": ",".join(map(str, coefs)), "Coefficient_Width": 16, "Coefficient_Sets": 1,
            "Quantization": "Integer_Coefficients", "Coefficient_Sign": "Signed", "Data_Width": din,
            "Filter_Type": ftype, "Decimation_Rate": dec, "Interpolation_Rate": interp,
            "Output_Rounding_Mode": "Convergent_Rounding_to_Even", "Output_Width": dout,
            "Number_Channels": 1, "Number_Paths": 2, "M_DATA_Has_TREADY": True, "Has_ARESETn": True,
            "RateSpecification": "Input_Sample_Period", "SamplePeriod": period,
            "Clock_Frequency": 100, "Sample_Frequency": 100}


def ddc_fft_body(n, sched, cic_out):
    def body(ip, ports, entry):
        D, M, CI, FI, F = ports["dds"], ports["cmpy"], ports["cic"], ports["fir"], ports["fft"]
        mw = M["m_axis_dout_tdata"][1] // 2
        cw = CI["m_axis_data_tdata"][1]
        text, cfg = config_once("f", sched_word(True, sched), F["s_axis_config_tdata"][1])
        t = text
        t += (f"  wire [31:0] osc_dout, fir_dout, f_dout;\n  wire [{2 * mw - 1}:0] mix_dout;\n"
              f"  wire [{cw - 1}:0] ci_dout, cq_dout;\n"
              "  wire osc_valid, osc_ready, mix_valid, ci_valid, ci_ready, cq_valid, cq_ready;\n"
              "  wire fir_valid, fir_ready, f_rdy;\n")
        t += inst(f"{ip}_dds", D, {"aclk": "aclk", "aresetn": "aresetn", "m_axis_data_tdata": "osc_dout",
                                   "m_axis_data_tvalid": "osc_valid", "m_axis_data_tready": "osc_ready"}, "u_osc")
        t += fork("mx", 2, "mix_valid")
        t += inst(f"{ip}_cmpy", M, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_a_tdata": f"{{{M['s_axis_a_tdata'][1] - 16}'d0, s_axis_tdata[15:0]}}",
            "s_axis_a_tvalid": "s_axis_tvalid", "s_axis_a_tready": "s_axis_tready",
            "s_axis_b_tdata": "osc_dout", "s_axis_b_tvalid": "osc_valid", "s_axis_b_tready": "osc_ready",
            "m_axis_dout_tdata": "mix_dout", "m_axis_dout_tvalid": "mix_valid", "m_axis_dout_tready": "mx_take"}, "u_mix")
        for tag, lo, idx in (("ci", 0, 0), ("cq", mw, 1)):
            win = CI["s_axis_data_tdata"][1]
            t += inst(f"{ip}_cic", CI, {"aclk": "aclk", "aresetn": "aresetn",
                "s_axis_data_tdata": f"{{{{{win - 18}{{mix_dout[{lo + 17}]}}}}, mix_dout[{lo + 17}:{lo}]}}",
                "s_axis_data_tvalid": f"mx_valid[{idx}]", "s_axis_data_tready": f"mx_ready[{idx}]",
                "m_axis_data_tdata": f"{tag}_dout", "m_axis_data_tvalid": f"{tag}_valid",
                "m_axis_data_tready": f"{tag}_ready"}, f"u_{tag}")
        t += join2("cj", "ci", "cq")
        t += "  wire cj_ready;\n"
        t += counter("in", n, "fir_valid && fir_ready")
        t += inst(f"{ip}_fir", FI, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_data_tdata": "{cq_dout, ci_dout}", "s_axis_data_tvalid": "cj_valid", "s_axis_data_tready": "cj_ready",
            "m_axis_data_tdata": "fir_dout", "m_axis_data_tvalid": "fir_valid", "m_axis_data_tready": "fir_ready"}, "u_fir")
        t += "  assign fir_ready = f_cfg_done && f_rdy;\n"
        t += inst(f"{ip}_fft", F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg,
            "s_axis_data_tdata": "fir_dout", "s_axis_data_tvalid": "fir_valid && f_cfg_done",
            "s_axis_data_tready": "f_rdy", "s_axis_data_tlast": "in_last",
            "m_axis_data_tdata": "f_dout", "m_axis_data_tvalid": "m_axis_tvalid", "m_axis_data_tready": "m_axis_tready"}, F), "u_fft")
        t += "  assign m_axis_tdata = f_dout;\n"
        return t
    return body


def ddc_fft(name, *, phase_bits=12, tune=291, cic_rate=8, cic_stages=3, n=256, sched=(3, 2, 2, 2)):
    pinc = (1 << phase_bits) - tune
    cic_cfg, cic_out = cic_dec_config(cic_rate, cic_stages, 18)
    coefs = lowpass(31, 0.22, 16)
    full = math.ceil(math.log2(sum(abs(c) for c in coefs) * 2 ** (cic_out - 1))) + 1
    subs = (("dds", "xilinx.com:ip:dds_compiler:6.0", dds_osc_config(phase_bits, pinc)),
            ("cmpy", CMPY, cmpy_config(16, 16, 18)),
            ("cic", "xilinx.com:ip:cic_compiler:4.0", cic_cfg),
            ("fir", "xilinx.com:ip:fir_compiler:7.2", fir2_config(coefs, cic_out, 16)),
            ("fft", XFFT, xfft_config(n, rounding="convergent_rounding")))
    add(name, "ddc_fft", "xilinx.com:chain:dds+cmpy+cic+fir+fft:1", {},
        Chain(ddc_fft_body(n, list(sched), cic_out), in_lanes=1, in_bits=16, out_lanes=2, out_bits=16),
        {"input": fmt(16, 0), "output": fmt(16, 0), "phase_bits": phase_bits, "pinc": pinc, "osc_offset": 1,
         "cic_rate": cic_rate, "cic_stages": cic_stages, "fir_coefficients": coefs, "fir_drop": full - 16,
         "schedule": list(sched), "N": n, "sim_samples": 4 * n * cic_rate * 2 + 1024}, tier="thousands", subs=subs)


ddc_fft("ddc_fft256")


def cic_int_config(rate, stages, din):
    dout = din + math.ceil(stages * math.log2(rate) - math.log2(rate))
    return {"Filter_Type": "Interpolation", "Fixed_Or_Initial_Rate": rate, "Number_Of_Stages": stages,
            "Differential_Delay": 1, "Input_Data_Width": din, "Quantization": "Full_Precision",
            "Output_Data_Width": dout, "HAS_DOUT_TREADY": True, "HAS_ARESETN": True,
            "Sample_Rate_Changes": "Fixed", "RateSpecification": "Sample_Period", "SamplePeriod": rate,
            "Clock_Frequency": 100}, dout


def ofdm_tx_body(n, cp, sched, cic_out):
    def body(ip, ports, entry):
        F, FI, CI, M, D = ports["fft"], ports["fir"], ports["cic"], ports["cmpy"], ports["dds"]
        aw = M["s_axis_a_tdata"][1] // 2
        cw = CI["m_axis_data_tdata"][1]
        word = cp | (sched_word(False, sched) << 8)
        text, cfg = config_once("f", word, F["s_axis_config_tdata"][1])
        t = text + counter("in", n, "s_axis_tvalid && s_axis_tready")
        t += (f"  wire [31:0] f_dout, fir_dout, osc_dout, mix_dout;\n  wire [{cw - 1}:0] ci_dout, cq_dout;\n"
              "  wire f_valid, f_ready, f_rdy, fir_valid, ci_valid, ci_ready, cq_valid, cq_ready, cj_ready;\n"
              "  wire osc_valid, osc_ready;\n")
        t += "  assign s_axis_tready = f_cfg_done && f_rdy;\n"
        t += inst(f"{ip}_fft", F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg,
            "s_axis_data_tdata": "s_axis_tdata", "s_axis_data_tvalid": "s_axis_tvalid && f_cfg_done",
            "s_axis_data_tready": "f_rdy", "s_axis_data_tlast": "in_last",
            "m_axis_data_tdata": "f_dout", "m_axis_data_tvalid": "f_valid", "m_axis_data_tready": "f_ready"}, F), "u_ifft")
        t += fork("fo", 2, "fir_valid")
        t += inst(f"{ip}_fir", FI, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_data_tdata": "f_dout", "s_axis_data_tvalid": "f_valid", "s_axis_data_tready": "f_ready",
            "m_axis_data_tdata": "fir_dout", "m_axis_data_tvalid": "fir_valid", "m_axis_data_tready": "fo_take"}, "u_fir")
        for tag, lo, idx in (("ci", 0, 0), ("cq", 16, 1)):
            t += inst(f"{ip}_cic", CI, {"aclk": "aclk", "aresetn": "aresetn",
                "s_axis_data_tdata": f"fir_dout[{lo + 15}:{lo}]", "s_axis_data_tvalid": f"fo_valid[{idx}]",
                "s_axis_data_tready": f"fo_ready[{idx}]", "m_axis_data_tdata": f"{tag}_dout",
                "m_axis_data_tvalid": f"{tag}_valid", "m_axis_data_tready": f"{tag}_ready"}, f"u_{tag}")
        t += join2("cj", "ci", "cq")
        t += inst(f"{ip}_dds", D, {"aclk": "aclk", "aresetn": "aresetn", "m_axis_data_tdata": "osc_dout",
                                   "m_axis_data_tvalid": "osc_valid", "m_axis_data_tready": "osc_ready"}, "u_osc")
        a_data = (f"{{{{{aw - cic_out}{{cq_dout[{cic_out - 1}]}}}}, cq_dout[{cic_out - 1}:0], "
                  f"{{{aw - cic_out}{{ci_dout[{cic_out - 1}]}}}}, ci_dout[{cic_out - 1}:0]}}")
        t += inst(f"{ip}_cmpy", M, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_a_tdata": a_data, "s_axis_a_tvalid": "cj_valid", "s_axis_a_tready": "cj_ready",
            "s_axis_b_tdata": "osc_dout", "s_axis_b_tvalid": "osc_valid", "s_axis_b_tready": "osc_ready",
            "m_axis_dout_tdata": "mix_dout", "m_axis_dout_tvalid": "m_axis_tvalid", "m_axis_dout_tready": "m_axis_tready"}, "u_mix")
        t += "  assign m_axis_tdata = mix_dout;\n"
        return t
    return body


def ofdm_tx(name, *, n=64, cp=16, sched=(2, 2, 2), cic_rate=4, cic_stages=3, phase_bits=12, tune=455):
    coefs = lowpass(31, 0.23, 16)
    branch = max(sum(abs(c) for c in coefs[k::2]) for k in range(2))
    full = math.ceil(math.log2(branch * 2 ** 15)) + 1
    cic_cfg, cic_out = cic_int_config(cic_rate, cic_stages, 16)
    mix_full = cic_out + 16 + 1
    fft_cfg = xfft_config(n, cyclic_prefix_insertion=True)
    subs = (("fft", XFFT, fft_cfg),
            ("fir", "xilinx.com:ip:fir_compiler:7.2", fir2_config(coefs, 16, 16, ftype="Interpolation", dec=1, interp=2, period=2)),
            ("cic", "xilinx.com:ip:cic_compiler:4.0", cic_cfg),
            ("dds", "xilinx.com:ip:dds_compiler:6.0", dds_osc_config(phase_bits, tune)),
            ("cmpy", CMPY, cmpy_config(cic_out, 16, 16)))
    add(name, "ofdm_tx", "xilinx.com:chain:ifft+fir+cic+dds+cmpy:1", {},
        Chain(ofdm_tx_body(n, cp, list(sched), cic_out), in_lanes=2, in_bits=16, out_lanes=2, out_bits=16),
        {"input": fmt(16, 0), "output": fmt(16, 0), "N": n, "cp": cp, "schedule": list(sched),
         "fir_coefficients": coefs, "fir_drop": full - 16, "cic_rate": cic_rate, "cic_stages": cic_stages,
         "phase_bits": phase_bits, "pinc": tune, "osc_offset": 1, "mix_drop": mix_full - 16,
         "sim_samples": 640}, tier="thousands", subs=subs)


ofdm_tx("ofdm_tx64")


def fft_power_body(n, sched):
    def body(ip, ports, entry):
        F, CV, ML, AD = ports["fft"], ports["cvt"], ports["mul"], ports["add"]
        text, cfg = config_once("f", sched_word(True, sched), F["s_axis_config_tdata"][1])
        t = text + counter("in", n, "s_axis_tvalid && s_axis_tready")
        t += ("  wire [31:0] f_dout, cr_dout, cq_dout, pr_dout, pq_dout, sum_dout;\n"
              "  wire f_valid, f_rdy, cr_valid, cq_valid, pr_valid, pr_ready, pq_valid, pq_ready;\n")
        t += "  assign s_axis_tready = f_cfg_done && f_rdy;\n"
        t += fork("fo", 2, "f_valid")
        t += inst(f"{ip}_fft", F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg,
            "s_axis_data_tdata": "s_axis_tdata", "s_axis_data_tvalid": "s_axis_tvalid && f_cfg_done",
            "s_axis_data_tready": "f_rdy", "s_axis_data_tlast": "in_last",
            "m_axis_data_tdata": "f_dout", "m_axis_data_tvalid": "f_valid", "m_axis_data_tready": "fo_take"}, F), "u_fft")
        for tag, lo, idx in (("cr", 0, 0), ("cq", 16, 1)):
            t += fork(f"{tag}f", 2, f"{tag}_valid")
            t += inst(f"{ip}_cvt", CV, {"aclk": "aclk", "aresetn": "aresetn",
                "s_axis_a_tdata": f"f_dout[{lo + 15}:{lo}]", "s_axis_a_tvalid": f"fo_valid[{idx}]",
                "s_axis_a_tready": f"fo_ready[{idx}]", "m_axis_result_tdata": f"{tag}_dout",
                "m_axis_result_tvalid": f"{tag}_valid", "m_axis_result_tready": f"{tag}f_take"}, f"u_{tag}")
            p = "pr" if tag == "cr" else "pq"
            t += inst(f"{ip}_mul", ML, {"aclk": "aclk", "aresetn": "aresetn",
                "s_axis_a_tdata": f"{tag}_dout", "s_axis_a_tvalid": f"{tag}f_valid[0]", "s_axis_a_tready": f"{tag}f_ready[0]",
                "s_axis_b_tdata": f"{tag}_dout", "s_axis_b_tvalid": f"{tag}f_valid[1]", "s_axis_b_tready": f"{tag}f_ready[1]",
                "m_axis_result_tdata": f"{p}_dout", "m_axis_result_tvalid": f"{p}_valid",
                "m_axis_result_tready": f"{p}_ready"}, f"u_{p}")
        t += inst(f"{ip}_add", AD, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_a_tdata": "pr_dout", "s_axis_a_tvalid": "pr_valid", "s_axis_a_tready": "pr_ready",
            "s_axis_b_tdata": "pq_dout", "s_axis_b_tvalid": "pq_valid", "s_axis_b_tready": "pq_ready",
            "m_axis_result_tdata": "sum_dout", "m_axis_result_tvalid": "m_axis_tvalid",
            "m_axis_result_tready": "m_axis_tready"}, "u_add")
        t += "  assign m_axis_tdata = sum_dout;\n"
        return t
    return body


def fp_config(op, prec, extra=None):
    return {"Operation_Type": op, **prec, "Flow_Control": "Blocking", "Has_RESULT_TREADY": True,
            "Has_ARESETn": True, "Maximum_Latency": True, **(extra or {})}


def fft_power_f32(name, n, sched):
    subs = (("fft", XFFT, xfft_config(n, rounding="convergent_rounding")),
            ("cvt", "xilinx.com:ip:floating_point:7.1",
             fp_config("Fixed_to_float", {"A_Precision_Type": "Custom", "C_A_Exponent_Width": 1,
                                          "C_A_Fraction_Width": 15, "Result_Precision_Type": "Single"})),
            ("mul", "xilinx.com:ip:floating_point:7.1", fp_config("Multiply", F32, {"C_Mult_Usage": "Full_Usage"})),
            ("add", "xilinx.com:ip:floating_point:7.1", fp_config("Add_Subtract", F32, {"Add_Sub_Value": "Add"})))
    add(name, "fft_power_f32", "xilinx.com:chain:fft+float:1", {},
        Chain(fft_power_body(n, sched), in_lanes=2, in_bits=16, out_lanes=1, out_bits=32),
        {"input": fmt(16, 0), "output": fmt(32, 0, False), "N": n, "schedule": sched}, tier="thousands", subs=subs)


fft_power_f32("fft_power_f32_1024", 1024, [3, 2, 2, 2, 2])


def ofdm_rx_body(n, cp, sched, cic_out):
    def body(ip, ports, entry):
        D, M, CI, FI, F, C = (ports[k] for k in ("dds", "cmpy", "cic", "fir", "fft", "cordic"))
        mw = M["m_axis_dout_tdata"][1] // 2
        cw = CI["m_axis_data_tdata"][1]
        text, cfg = config_once("f", sched_word(True, sched), F["s_axis_config_tdata"][1])
        t = text
        t += (f"  wire [31:0] osc_dout, fir_dout, f_dout, c_dout;\n  wire [{2 * mw - 1}:0] mix_dout;\n"
              f"  wire [{cw - 1}:0] ci_dout, cq_dout;\n"
              "  wire osc_valid, osc_ready, mix_valid, ci_valid, ci_ready, cq_valid, cq_ready, cj_ready;\n"
              "  wire fir_valid, fir_ready, f_rdy, f_valid, f_ready;\n")
        t += inst(f"{ip}_dds", D, {"aclk": "aclk", "aresetn": "aresetn", "m_axis_data_tdata": "osc_dout",
                                   "m_axis_data_tvalid": "osc_valid", "m_axis_data_tready": "osc_ready"}, "u_osc")
        t += fork("mx", 2, "mix_valid")
        t += inst(f"{ip}_cmpy", M, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_a_tdata": "s_axis_tdata", "s_axis_a_tvalid": "s_axis_tvalid", "s_axis_a_tready": "s_axis_tready",
            "s_axis_b_tdata": "osc_dout", "s_axis_b_tvalid": "osc_valid", "s_axis_b_tready": "osc_ready",
            "m_axis_dout_tdata": "mix_dout", "m_axis_dout_tvalid": "mix_valid", "m_axis_dout_tready": "mx_take"}, "u_mix")
        for tag, lo, idx in (("ci", 0, 0), ("cq", mw, 1)):
            win = CI["s_axis_data_tdata"][1]
            t += inst(f"{ip}_cic", CI, {"aclk": "aclk", "aresetn": "aresetn",
                "s_axis_data_tdata": f"{{{{{win - 18}{{mix_dout[{lo + 17}]}}}}, mix_dout[{lo + 17}:{lo}]}}",
                "s_axis_data_tvalid": f"mx_valid[{idx}]", "s_axis_data_tready": f"mx_ready[{idx}]",
                "m_axis_data_tdata": f"{tag}_dout", "m_axis_data_tvalid": f"{tag}_valid",
                "m_axis_data_tready": f"{tag}_ready"}, f"u_{tag}")
        t += join2("cj", "ci", "cq")
        t += inst(f"{ip}_fir", FI, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_data_tdata": "{cq_dout, ci_dout}", "s_axis_data_tvalid": "cj_valid", "s_axis_data_tready": "cj_ready",
            "m_axis_data_tdata": "fir_dout", "m_axis_data_tvalid": "fir_valid", "m_axis_data_tready": "fir_ready"}, "u_fir")
        # cyclic prefix removal: the first CP samples of every CP+N block are accepted and dropped
        t += counter("sym", n + cp, "fir_valid && fir_ready")
        t += f"  wire in_cp = sym_count < {cp};\n"
        t += "  assign fir_ready = in_cp ? 1'b1 : (f_cfg_done && f_rdy);\n"
        t += inst(f"{ip}_fft", F, xfft_tail({"aclk": "aclk", "aresetn": "aresetn", **cfg,
            "s_axis_data_tdata": "fir_dout", "s_axis_data_tvalid": "fir_valid && !in_cp && f_cfg_done",
            "s_axis_data_tready": "f_rdy", "s_axis_data_tlast": "sym_last",
            "m_axis_data_tdata": "f_dout", "m_axis_data_tvalid": "f_valid", "m_axis_data_tready": "f_ready"}, F), "u_fft")
        t += inst(f"{ip}_cordic", C, {"aclk": "aclk", "aresetn": "aresetn",
            "s_axis_cartesian_tdata": "f_dout", "s_axis_cartesian_tvalid": "f_valid",
            "s_axis_cartesian_tready": "f_ready", "m_axis_dout_tdata": "c_dout",
            "m_axis_dout_tvalid": "m_axis_tvalid", "m_axis_dout_tready": "m_axis_tready"}, "u_cordic")
        t += "  assign m_axis_tdata = c_dout;\n"
        return t
    return body


def ofdm_rx(name, *, n=64, cp=16, sched=(1, 1, 1), cic_rate=4, cic_stages=3, phase_bits=12, tune=455):
    pinc = (1 << phase_bits) - tune
    cic_cfg, cic_out = cic_dec_config(cic_rate, cic_stages, 18)
    coefs = lowpass(31, 0.22, 16)
    full = math.ceil(math.log2(sum(abs(c) for c in coefs) * 2 ** (cic_out - 1))) + 1
    cordic_cfg = {"Functional_Selection": "Translate", "Input_Width": 16, "Output_Width": 16,
                  "Round_Mode": "Truncate", "Architectural_Configuration": "Parallel", "Phase_Format": "Radians",
                  "Coarse_Rotation": True, "flow_control": "Blocking", "out_tready": True, "ARESETN": True,
                  "Compensation_Scaling": "LUT_based"}
    subs = (("dds", "xilinx.com:ip:dds_compiler:6.0", dds_osc_config(phase_bits, pinc)),
            ("cmpy", CMPY, cmpy_config(16, 16, 18)),
            ("cic", "xilinx.com:ip:cic_compiler:4.0", cic_cfg),
            ("fir", "xilinx.com:ip:fir_compiler:7.2", fir2_config(coefs, cic_out, 16)),
            ("fft", XFFT, xfft_config(n, rounding="convergent_rounding")),
            ("cordic", "xilinx.com:ip:cordic:6.0", cordic_cfg))
    per = (n + cp) * cic_rate * 2
    add(name, "ofdm_rx", "xilinx.com:chain:dds+cmpy+cic+fir+fft+cordic:1", {},
        Chain(ofdm_rx_body(n, cp, list(sched), cic_out), in_lanes=2, in_bits=16, out_lanes=2, out_bits=16),
        {"input": fmt(16, 0), "output": fmt(16, 0), "phase_bits": phase_bits, "pinc": pinc, "osc_offset": 1,
         "cic_rate": cic_rate, "cic_stages": cic_stages, "fir_coefficients": coefs, "fir_drop": full - 16,
         "N": n, "cp": cp, "schedule": list(sched), "sim_samples": 12 * per}, tier="thousands", subs=subs)


ofdm_rx("ofdm_rx64")
