# vivado_algo

Harness projects whose Python is the algorithm as you would prototype it:
numpy/scipy in floating point (`np.fft.fft`, `signal.firwin` + `lfilter`,
`np.angle`, `1 / (1 + np.exp(-x))`, `q v q*`, ...). Nothing in a `main.py`
mentions a bit width, a rounding rule or an IP quirk. The fixed-point formats
are in `params.yaml` only, and they match the ports of the Vivado IP design
that implements the same computation, so the IP is a like-for-like baseline.

Unlike `../vivado_match` (bit-exact models of IP configurations), nothing here
is exact. The IP is measured the same way an agent's RTL is: sim.py precision
(log2(peak / RMS error) per output group) against the float reference, plus
throughput, latency, LUT/FF/DSP/RAM and routed Fmax. Each number is reported
on its own; there is no pass/fail.

Each `<name>/` holds only `main.py` and `params.yaml` (what `convert.py`
copies). Neither names the IP. Everything about the IP lives in `_ip/`.

```sh
# agents
python convert.py -m claude:sonnet -t Projects/vivado_algo/list.txt
python convert.py -m claude:sonnet -t Projects/vivado_algo/list_thousands.txt

# the IP baseline (from Projects/vivado_algo/_ip)
python vm.py projects          # write <name>/main.py + params.yaml (+ list*.txt)
python vm.py ip ['fft_*']      # Vivado: create the cores, connect them, one funcsim netlist
python vm.py prove [names]     # sim.py golden/<name> <name>    -> results/<name>.sim.json
python vm.py synth [names]     # synth.py --implement            -> results/<name>.synth.json
python vm.py report            # results.md
```

## Stimulus

Each `generate()` draws test signals from the region the algorithm is meant
for: realistic tone/noise mixtures, constellations, preambles. It keeps away
from points where the ideal output is ill-conditioned, e.g. angles of
near-zero vectors, z/|z| near 0, double quadratic roots, degenerate
triangles. Otherwise a run would spend its time on error that no
implementation, including the IP, can remove. Where some such samples are
unavoidable (Schmidl-Cox at preamble boundaries), they are a separate,
non-primary measurement group (`angle_weak_signal`).

## How the IP side is built (`_ip/`)

* `models/<family>.py` is copied verbatim to `<name>/main.py`.
* `catalog.py` holds one entry per project: algorithm parameters, plus a
  `build(model, params)` that returns a `graph.Graph` of IP cores. Filter
  coefficients, mixer frequencies, matrices and so on are taken from the
  loaded `main.py` (`model.taps()`, `model.weights()`, ...), so the IP
  implements exactly the reference's design, quantized. The graph also states
  the harness formats that go into params.yaml. Each format comment in the
  catalog follows the fraction bits through every core. `expect` pins the port
  widths those formats were derived from, so a mismatch fails the build
  instead of silently mis-scaling.
* `graph.py` writes the connecting module `chain_core` (and the harness
  wrapper `vrp_top`). It only moves bits: field slicing, sign extension,
  appending zero LSBs, forks with per-consumer done flags, joins, TLAST
  counters, one-time configuration words. Clock-enable cores (c_addsub,
  mult_gen, c_shift_ram) become stream stages. Every arithmetic step is an IP
  core. Where a core's input channels arrive through paths of different
  latency (an FMA chain reusing x, a mixer fed by a free-running oscillator),
  the early channel goes through a small FIFO sized from the cores' reported
  latencies (`vrp_fifo`, storage only). Without it, a fork stalls on the IP's
  shallow input buffers and the float chains ran at 5–16 cycles/sample
  instead of 1.
* `vm.py ip` creates the cores (port lists from their instantiation
  templates), writes `chain_core.v`, then synthesizes all cores and
  chain_core as one out-of-context netlist (`write_verilog -mode funcsim`).
  That goes to `golden/<name>/rtl/ip.v`, laid out like a conversion directory
  so sim.py/synth.py measure it exactly as they measure agents.

IP used: xfft (pipelined, radix-4/radix-2 burst, radix-2 lite, single-precision
floating point), fir_compiler (single rate, decimation, interpolation,
multi-path, multi-channel TDM, half-band, Hilbert taps), cic_compiler,
dds_compiler (fixed and streaming phase increment, Taylor-corrected LUT),
cordic (translate, rotate, sin/cos, sinh/cosh, atanh, square root), cmpy,
div_gen (high radix), floating_point (add/sub, mul, FMA, divide, sqrt,
reciprocal, reciprocal square root, exp, log, accumulator, fixed↔float),
mult_gen, c_addsub, c_shift_ram.

Multi-channel inputs (`multichannel_lowpass8`, `beamform8`, ...) are numpy
arrays of shape (samples, channels). The IP design picks its own lanes per
beat (`IN_LANES`/`OUT_LANES` in vrp_top), as an agent's RTL may, so the TDM
FIR takes one channel value per beat.

Results: `_ip/results.md`.
