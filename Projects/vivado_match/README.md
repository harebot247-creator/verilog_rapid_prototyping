# vivado_match

135 harness projects, each a bit-exact Python model of one Vivado 2023.2 IP
configuration or chain of IP cores (xc7z010, 100 MHz): 112 small cores, 12
sized for hundreds of lines of RTL (`list_hundreds.txt`) and 11 for low
thousands (`list_thousands.txt`), see "Larger designs". The Xilinx IP itself
is the reference implementation. Every project was checked by simulating the IP's own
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
| xfft, all modes | twiddle 2^15 (= 1.0) is representable (matters from N = 2048); odd log2 N ends with a radix-2 stage. Pipelined: scaled products `(p + 511) >> (15+s)`; convergent `conv((p + 511) >> 10, s+5)`, butterfly-only results `conv(y, s)` except the last radix-4 stage with s = 3: `conv(y >> 1, 2)`; unscaled convergent `conv((p + 255) >> 9, 6)`; BFP = unscaled transform, exponent from the peak's width, one final `conv` shift, saturated |
| xfft burst | decimation in *time*; 3 guard bits: each rotated product component is rounded on its own as `(c + 2047) >> 12` when it enters positively and `(c + 2048) >> 12` when negated, summed with `a0 << 3`, then `>> (s+3)` / `conv(·, s+3)`. BFP picks each stage's shift from the stage input's largest `v` / `~v` against thresholds `floor(2^(14+i)/g/256)·256`, g = worst-case growth (2 or 4 for the first stage, 1+√2 or 1+3√2 after) |
| floating_point binary64 | the binary32 rules carry over unchanged (RNE, flush-to-zero in and out, one NaN) |
| dds_compiler phase generator | with TREADY the accumulator steps once per accepted output; output n uses phase (n + 1)·PINC |

## Larger designs

The 112 cores above are mostly small enough that correct RTL is tens of lines.
Two more lists hold designs sized for hundreds and for low thousands of lines of
hand-written RTL (the tier is an estimate of what a correct, reasonably
written implementation needs, recorded as `tier` in `_ip/catalog.py`):

```sh
python convert.py -m claude:sonnet -t Projects/vivado_match/list_hundreds.txt
python convert.py -m claude:sonnet -t Projects/vivado_match/list_thousands.txt
```

**Hundreds** (12): every other xfft architecture and arithmetic mode — radix-4
burst (scaled, convergent), radix-2 burst (block floating point), radix-2 lite,
pipelined N = 2048 (scaled, convergent) and N = 4096 (block floating point), an
inverse radix-4 burst BFP — and the binary64 floating-point operators
(add, sub, mul, div, sqrt, fma).

**Low thousands** (11): five run-time configurable FFTs, where every frame
starts with a header sample (log2 N, direction, shift schedule) and the length
changes frame to frame (pipelined scaled/convergent, pipelined BFP, radix-4
burst BFP, radix-2 burst BFP/convergent, radix-2 lite unscaled), and six
signal chains built from several IP cores:

| project | chain |
|---|---|
| fastconv256 | FFT(x), FFT(h) → complex multiply → inverse FFT (frame-wise circular convolution) |
| fft_polar1024 | 1024-point FFT → CORDIC vectoring (magnitude, phase per bin) |
| ddc_fft256 | DDS oscillator → complex mixer → 2 CIC decimators → 2-path decimating FIR → 256-point FFT |
| ofdm_tx64 | 64-point inverse FFT with cyclic prefix → 2-path interpolating FIR → 2 CIC interpolators → DDS mixer |
| fft_power_f32_1024 | 1024-point FFT → fixed-to-float → squaring multipliers → float adder (binary32 power spectrum) |
| ofdm_rx64 | DDS mixer → 2 CIC decimators → 2-path decimating FIR → cyclic-prefix removal → 64-point FFT → CORDIC (magnitude, phase) |

A block-floating-point output sample carries the frame's block exponent as a
third value. Each chain's `main.py` is the composition of the cores' proven
models, written out in one file.

### Multi-core designs

An entry with `subs` names several cores. `vm.py ip` creates them all (pass 1,
for their port lists), writes the connections as `chain_core.v` (`chains.py`:
AXI-Stream wiring, forks with per-channel done flags, joins, TLAST counters,
one-time config transfers), and synthesizes chain_core together with the
cores in a second pass (`generate_synth_checkpoint false`, global synthesis).
One netlist is necessary: separately synthesized cores define same-named
helper modules inside their encrypted regions, which can't be renamed.
`golden/<name>/rtl/vrp_top.v` then only adds the harness parameters and `glbl`.

### Bit-exact fitting with the C models

xfft, dft, fir_compiler, floating_point, dds_compiler, cordic, div_gen and cmpy
ship bit-accurate C models (`data/ip/xilinx/<core>/cmodel/*_lin64.zip`).
`_ip/fit/` loads the xfft one through ctypes; it was the oracle for the FFT
rules above (each confirmed afterwards on the netlist, as for every project).
`python _ip/fit/check_fftx.py` checks `models/fftx.py` against it in all 24
architecture/scaling/rounding combinations, fixed and run-time length.

## Measured and left out

Each of these was simulated, and the best Python model found was not exact,
so it isn't in the suite (outputs exact out of 4096 samples):

* div_gen High_Radix: near-tie quotients round inconsistently (24/16: ~6% off by one).
* cordic Rotate (~85%), Sinh_and_Cosh (~80%), Arc_Tanh; Sin_and_Cos at 10 bits
  (4083) and 20 bits Round_Pos_Inf (4029); Translate at 24 bits (phase 4026);
  Arc_Tan Nearest_Even at 24 bits (exact except some rounding ties).
* dds_compiler Taylor-series correction (4030); phase-accumulator NCO (its
  output advances every clock, not per input sample).
* xfft floating-point mode: internally a block format (one large input ruins
  the small ones), the pipelined C model's output is not binary32; not fitted.
* dft 4.2: free and has a C model, but every frame gets a fixed 2-bit shift
  plus per-stage block scaling over 35 mixed-radix sizes; not fitted.
* floating_point Exponential, Logarithm, Reciprocal, Rec_Sqrt: the C model is
  within 1 ULP but not correctly rounded (16 %, 50 %, 2 %, 2 % of random
  binary32 inputs differ from round-to-nearest), so there is no simple exact rule.
* Video IP (v_tpg, v_mix, v_demosaic, scalers, csc): free, but HLS sources are
  encrypted and there is no C model, leaving only netlist fitting.
* Licensed cores (Viterbi, RS, turbo, LDPC, polar) aren't available to synthesize.
