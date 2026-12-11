Worked example: a finished conversion of a different project (addsub_add_s16),
shown so you can see the interface, the lane packing and what a finished,
measured result looks like. It is not your task; do not copy its arithmetic.

Its main.py:
```python
"""Pipelined adder / subtracter.

Each input sample is (a, b), or just a when B_CONST is set and b is that
constant.  The output is a + b (mode add) or a - b (mode subtract), one bit
wider than the operands, so it never overflows.
"""

import numpy as np

# params.yaml: bits, signed, mode (add | subtract), b_const (or null)


def operand(rng, n, bits, signed):
    low, high = (-(1 << (bits - 1)), 1 << (bits - 1)) if signed else (0, 1 << bits)
    v = rng.integers(low, high, n, dtype=np.int64).astype(object)
    v[:3] = [low, high - 1, 0][:min(3, n)]
    return v


def generate(samples, rng):
    a = operand(rng, samples, bits, signed)
    b = np.full(samples, b_const, dtype=object) if b_const is not None else operand(rng, samples, bits, signed)[::-1]
    y = a + b if mode == "add" else a - b
    x = a if b_const is not None else np.column_stack([a, b])
    return dict(x=np.asarray(x, dtype=float), y=np.asarray(y, dtype=float), ready=np.arange(1, samples + 1))
```

Its params.yaml:
```yaml
part: xc7z010clg400-1
input:
  bits: 16
  frac: 0
  signed: true
output:
  bits: 17
  frac: 0
  signed: true
bits: 16
signed: true
mode: add
b_const: null
target:
  frequency: 100000000
sim_samples: 4096
```

Its rtl/top.sv (two input scalars per sample, so IN_LANES = 2):
```systemverilog
module top #(
    parameter integer IN_LANES = 2,
    parameter integer OUT_LANES = 1
) (
    input  logic        aclk,
    input  logic        aresetn,
    input  logic        s_axis_tvalid,
    input  logic [31:0] s_axis_tdata,
    output logic        s_axis_tready,
    output logic        m_axis_tvalid,
    output logic [16:0] m_axis_tdata,
    input  logic        m_axis_tready
);
    logic signed [15:0] a;
    logic signed [15:0] b;
    logic signed [16:0] sum;
    logic signed [16:0] sum_comb;

    assign a = $signed(s_axis_tdata[15:0]);
    assign b = $signed(s_axis_tdata[31:16]);
    assign sum_comb = {a[15], a} + {b[15], b};
    assign s_axis_tready = !m_axis_tvalid || m_axis_tready;

    always_ff @(posedge aclk) begin
        if (!aresetn) begin
            m_axis_tvalid <= 1'b0;
            m_axis_tdata <= '0;
        end else if (s_axis_tready) begin
            m_axis_tvalid <= s_axis_tvalid;
            if (s_axis_tvalid)
                m_axis_tdata <= sum_comb;
        end
    end
endmodule
```

Its final measurements (sim, then synth --implement):
```
stream: 4096 input samples measured (4096 sent), 4096 output values; IN_LANES=2, OUT_LANES=1
throughput: 1 cycles/sample
latency: 1 cycles
bits of precision: inf
output group all: 0 mismatches / 4096 samples; RMSE=0.0
LUT: 19 17600 0.1%
DSP: 0 80 0.0%
RAM: 0 60 0.0%
Fmax: 364.3 MHz
```
