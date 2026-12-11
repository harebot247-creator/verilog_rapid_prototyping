# Conversion evaluator tools

Run from the conversion root. These commands already connect to the host
toolchain; no server startup, package installation or socket probing is needed.

    sim                       # random stream, precision and cycle measurements
    sim --samples 20000        # measure a longer (or shorter) stream prefix
    sim --drain-stall 20       # additionally test randomized output backpressure
    sim --rate 50000000        # optional paced-input experiment (samples/second)
    sim --simulator iverilog   # iverilog instead of the default xsim
    synth                     # resource counts and synthesis-estimated Fmax
    synth --paths 5            # show worst timing paths to guide pipelining
    synth --implement         # place and route: measured routed timing

Both accept --top MODULE if automatic top detection is ambiguous. No positional
paths are needed or accepted. sim always uses this conversion's Python copy;
the runner separately tests the original Python when you finish. These two
are the recorded measurements.

sim uses Vivado's xsim by default: about 6x faster than iverilog on long
streams, with ~3 s of fixed compile cost. iverilog compiles instantly, so it
can win for runs of a few thousand cycles.

## Vivado and xsim directly

The Xilinx tools (Vivado 2023.2) also run as ordinary commands, from anywhere
inside this conversion, with any arguments:

    vivado -mode batch -source x.tcl     # -mode batch is added if no -mode is given
    xvlog -sv a.sv b.sv; xelab -debug typical tb -s snap; xsim snap -R

They run on the host, jailed to this conversion directory (no network, nothing
else writable), and stream their output. At most 2 toolchain jobs run at once,
counting sim and synth; extra commands wait for a slot. There is no GUI.
When other conversions share the machine, any of these commands can also be
queued for a machine-wide slot; it then prints an "[evaluation service]
queued" notice about once a minute and runs when a slot frees. Keep waiting:
cancelling only loses the place in the queue.

`vtcl` keeps a `vivado -mode tcl` session open between calls, so state persists
and nothing restarts:

    vtcl 'open_checkpoint synthesis/post_route.dcp'      # once, ~10 s
    vtcl 'report_timing -max_paths 3 -return_string'     # then each query is instant
    vtcl -s simdbg 'exec xvlog -sv tb.sv rtl/top.sv 2>@1; exec xelab -debug typical tb -s dbg 2>@1'
    vtcl -s simdbg 'xsim dbg; run 20 us; get_value /tb/dut/state'
    vtcl -s simdbg 'restart; run all'                    # rerun without reloading
    vtcl -f script.tcl     vtcl < script.tcl
    vtcl --list            vtcl -s NAME --stop

Sessions are named (-s, default main; up to 4 open). Each call runs in your
current directory; exit status 1 means the Tcl code raised an error. Inside
Tcl, `exec` external tools with `2>@1` as the last word, or their stderr chatter
becomes an error. Use `xelab -debug typical` (or `-debug all`) when you want to
probe signals; `-debug off` is faster. A full session log is vtcl_NAME.log.
A synth run writes synthesis/post_synth.dcp, and --implement also
synthesis/post_route.dcp, so you can inspect the last design with
open_checkpoint, report_timing, report_utilization -hierarchical and
report_design_analysis without rerunning it. These commands are for exploration
and debugging; they are logged to vivado_commands.jsonl but are not measurements.

An exit status of zero from sim means it obtained a measurement, not that the
design is good. Precision = log2(peak reference magnitude / RMS error).
Every additional bit matters: 14 bits is better than 13. Cycles, precision,
resources and Fmax are continuous measurements, without performance cutoffs.
First get the computation right and cycles low, but design for the target clock
from the start: routed timing (synth --implement) is a hard requirement because
the design shares the FPGA with other logic. Stimuli are fresh and unseeded.
By default input is unthrottled so cycles/sample measures design capacity rather
than an input generator deliberately paced at the target. --rate sets a paced
run in input samples per second. Latency is measured from the input beat that
completes an output's data to the beat that carries it.

Every sim run writes IO/ (none of these files exist before the first sim).
IO/tb.sv contains the instantiated parameters, lane counts and widths, AXI
signal names and testbench. IO/vectors.hex holds the packed input beats;
input.log/output.log hold each accepted beat's index and cycle (output also
its packed data). IO/errors.json holds per-group measurements and the worst
mismatches. Precision is log2(peak / RMSE) per output group. Output bits that
are X or Z are measured as 0, and sim reports how many output values had any. These files are
plain text: write Python to decode and analyze them yourself (which output
values differ, error statistics, handshake timing) and import python/main.py
to compute generate() and its intermediate values for comparison with your RTL.
Lane 0 is least significant; complex values pack real then imaginary lanes.
For framed projects FRAC is dynamic and N is the frame length, not the inner
algorithm block size.

Synthesis Fmax is an estimate until --implement routes the design. A successful
tool execution does not alone imply timing closure: compare Fmax with target
frequency. LUT/DSP/RAM report used, available and percentage. Evaluations can take
several minutes; sim and synth each run one at a time, so a second request
waits for the first.

## How you are measured

evaluator/ holds a copy of the exact evaluator sources: sim.py (stimulus,
testbench generation in make_tb, scoring), vrp.py (top-module detection in
infer_top, parameter reading, the precision measurement) and synth.py. Read
them whenever this guide leaves a question open. Editing the copy changes
nothing: the measuring evaluators run outside this folder.

Each evaluation appends its measurements to evald.jsonl. IO/ and synthesis/
(reports and logs) hold the most recent sim and synth run.
