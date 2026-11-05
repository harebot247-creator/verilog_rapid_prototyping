# vivado_match

112 harness projects, each a bit-exact Python model of one Vivado 2023.2 IP
configuration (xc7z010, 100 MHz). The Xilinx IP itself is the reference
implementation. Every project was checked by simulating the IP's own
post-synthesis netlist through `sim.py` against the Python: **0 mismatches on
every output value**. A coding agent converting a project is then compared
with the IP on cycles, latency, LUT/DSP/RAM and Fmax (`_ip/results.md`).

Each `<name>/` folder holds only `main.py` and `params.yaml`, which is all
`convert.py` copies. Neither names the IP or its CONFIG values, so an agent
can't simply regenerate the core. Everything about the IP lives in `_ip/`.

```sh
# agents
python convert.py -m claude:sonnet -t Projects/vivado_match/list.txt
python convert.py -m codex -i Projects/vivado_match/f32_fma

# the IP baseline (from Projects/vivado_match/_ip)
python vm.py projects            # write <name>/main.py + params.yaml from catalog.py + models/
python vm.py ip ['cordic_*']     # Vivado: create_ip, OOC synth, funcsim netlist, wrapper (-j 6)
python vm.py prove [names]       # sim.py golden/<name> <name>   -> results/<name>.sim.json
python vm.py synth [names]       # synth.py --implement           -> results/<name>.synth.json
python vm.py report              # results.md
```

## How a golden design is built

`vm.py ip` creates the IP in an in-memory project, synthesizes it out of
context, and writes `write_verilog -mode funcsim` (primitives: LUT6, FDRE,
DSP48E1, RAMB18E1, plus encrypted cells) to `golden/<name>/rtl/ip.v`.
`wrap.py` generates `vrp_top.v`, which only moves bits between the harness
stream and the IP ports:

* AXI-Stream cores run in Blocking mode and are connected directly. A harness
  beat fans out to several IP input channels with per-channel done flags; the
  FFT config packet is sent once after reset; TLAST is generated per frame.
* Clock-enable cores (mult_gen, c_addsub, dsp_macro, ROMs, ECC) get a
  stall-correct valid pipeline. Stateful ones (c_accum, counters,
  c_shift_ram) are clocked once per accepted sample.
* `glbl` is instantiated inside the wrapper (`ifndef SYNTHESIS`), so the
  netlist's `glbl.GSR` references resolve and there is still a single top.
  The netlist is wrapped in `` `begin_keywords "1364-2005" ``, because the CIC
  netlist names a net `int`.

The one harness change: `sim.py`'s `xelab` now passes `-L unisims_ver`, so
Xilinx primitives resolve in simulation. It only affects modules the RTL
doesn't define itself, and synthesis already accepted them.

## What the Python had to learn from the IP

The IP HDL is encrypted, so the non-obvious behaviour was fitted against the
simulated netlist (`IO/outputs.npz`) and then confirmed on fresh random
stimulus:

| family | finding |
|---|---|
| floating_point | IEEE RNE; subnormals in/out flushed to zero; NaN = 0x7FC00000 / 0x7E00; FMA rounded once |
| div_gen radix-2 | signed fractional output is a *signed* fraction: `trunc(r·2^(F−1)/b)`; the quotient wraps in the dividend width (−2^(n−1)/−1 → −2^(n−1), found by a fresh-seed run) |
| dsp_macro / multadd | `(D+A)*B` needs `dreg_3`; xbip_multadd's C path is one cycle shorter (the wrapper delays C) |
| fir_compiler | full-precision width = ⌈log2(max polyphase Σ\|h\| · 2^(din−1))⌉+1; decimation output phase D−1 for D=2,4 but 1 for D=3 (explicit `decimation_phase`); an interpolator at one input/clock emits L outputs per beat |
| cic_compiler | decimator output m = acc[m·R] |
| dds_compiler (LUT) | amplitude is 2^(W−1) − **2**, round to nearest |
| ecc | check-bit parity masks read from one-hot inputs (`catalog.ECC_MASKS`); linear on every random word |
| cordic | iterations i = 1..W−2, internal W+⌈log2(W−2)⌉ bits; constants rounded except −π/2 = floor(−π/2·2^F); π fold = π/2 − (−π/2); vectoring starts the south quadrant at −(−π/2); compensation constant rounded to W+2 fraction bits, one rounding from the full product. The structure follows CERN CMS's validated emulator ([CordicXilinx.cc](https://github.com/cms-sw/cmssw/blob/CMSSW_7_6_X/L1Trigger/L1TCalorimeter/src/firmware/CordicXilinx.cc)) |
| xfft pipelined | radix-4 DIF (radix-2²), twiddles round(2^15·W), every twiddle product `(p + 255) >> 15`; all else exact |

## Measured and left out

Each of these was simulated, and the best Python model found was not exact,
so it isn't in the suite (outputs exact out of 4096 samples):

* div_gen High_Radix: near-tie quotients round inconsistently (24/16: ~6% off by one).
* cordic Rotate (~85%), Sinh_and_Cosh (~80%), Arc_Tanh; Sin_and_Cos at 10 bits
  (4083) and 20 bits Round_Pos_Inf (4029); Translate at 24 bits (phase 4026);
  Arc_Tan Nearest_Even at 24 bits (exact except some rounding ties).
* dds_compiler Taylor-series correction (4030); phase-accumulator NCO (its
  output advances every clock, not per input sample).
* xfft burst architectures (radix-4 burst, radix-2 lite).
* Licensed cores (Viterbi, RS, turbo, LDPC, polar) aren't available to synthesize.
