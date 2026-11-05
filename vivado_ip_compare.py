#!/usr/bin/env python3
"""Side-by-side comparison of a vivado_match conversion batch with the Vivado IP.

    python vivado_ip_compare.py conversion_test_010

For each conversion_*/ in the batch, the agent's numbers come from the closing
"original"-reference evaluations in evald.jsonl (the final sim and the final
routed synth). If the run never got there, the last recorded measurement is
used and marked with "*". The IP's numbers come from the baseline in
Projects/vivado_match/_ip/results/ (vm.py prove / vm.py synth): the Xilinx
core's own netlist simulated against the same Python and routed on the same part.

No pass/fail and no combined score: every metric is shown for both sides.
Prints a table and writes <batch>/vivado_ip_compare.md.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASELINE = ROOT / "Projects" / "vivado_match" / "_ip" / "results"


def number(text):
    match = re.match(r"\s*(-?[\d.]+(?:e[+-]?\d+)?)", str(text))
    return float(match.group(1)) if match else None


def ip_baseline(name: str) -> dict:
    out = {}
    sim_file, synth_file = BASELINE / f"{name}.sim.json", BASELINE / f"{name}.synth.json"
    if sim_file.exists():
        sim = json.loads(sim_file.read_text())
        groups = sim.get("measurements", {})
        out["mismatches"] = sum(g["mismatches"] for g in groups.values()) if groups else None
        out["samples"] = sum(g["samples"] for g in groups.values()) if groups else None
        bits = sim.get("bits of precision")
        out["precision"] = math.inf if bits == "inf" else number(bits)
        out["cycles"] = number(sim.get("throughput"))
        out["latency"] = number(sim.get("latency"))
    if synth_file.exists():
        synth = json.loads(synth_file.read_text())
        for key in ("LUT", "DSP", "RAM"):
            out[key.lower()] = number(synth.get(key))
        out["fmax"] = number(synth.get("Fmax"))
    return out


def last(records, tool, want=lambda r: True):
    hits = [r for r in records if r["tool"] == tool and want(r)]
    return hits[-1] if hits else None


def agent_result(conversion: Path) -> dict | None:
    log = conversion / "evald.jsonl"
    if not log.exists():
        return None
    records = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    if not records:
        return None
    original = lambda r: r.get("reference") == "original" and r.get("exit") == 0
    measured_sim = lambda r: r.get("exit") == 0 and "output_groups" in r
    routed = lambda r: r.get("exit") == 0 and r.get("fmax_mhz") is not None and r.get("timing_stage") == "routed"
    measured_synth = lambda r: r.get("exit") == 0 and r.get("lut") is not None
    sim = last(records, "sim", original)
    synth = last(records, "synth", original)
    provisional = []
    if sim is None:
        sim = last(records, "sim", measured_sim)
        provisional.append("sim")
    if synth is None:
        synth = last(records, "synth", routed) or last(records, "synth", measured_synth)
        provisional.append("synth")
    out = {"project": records[0]["project"], "provisional": provisional,
           "evaluations": len(records)}
    if sim:
        groups = sim.get("output_groups", {})
        out["mismatches"] = sum(g["mismatches"] for g in groups.values()) if groups else None
        out["samples"] = sum(g["samples"] for g in groups.values()) if groups else None
        out["precision"] = math.inf if sim.get("exact") else sim.get("precision_bits")
        out["cycles"] = sim.get("cycles_per_sample")
        out["latency"] = sim.get("latency_cycles")
    if synth:
        out.update(lut=synth.get("lut"), dsp=synth.get("dsp"), ram=synth.get("ram"),
                   fmax=synth.get("fmax_mhz"), timing_stage=synth.get("timing_stage"))
    run = conversion / "run.json"
    if run.exists():
        info = json.loads(run.read_text())
        out.update(status=info.get("status"), tokens=info.get("weighted_tokens"),
                   seconds=info.get("elapsed_seconds"), usd=(info.get("api_cost_estimate") or {}).get("usd"))
    return out


def fmt(value, digits=0):
    if value is None:
        return "—"
    if isinstance(value, float) and math.isinf(value):
        return "exact" if value > 0 else "-inf"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.{max(digits, 1)}f}" if digits or abs(value) < 100 else f"{value:.0f}"
    return f"{int(value)}"


def pair(ip, agent, digits=0):
    return fmt(ip, digits), fmt(agent, digits)


def mismatch_text(r):
    if r.get("mismatches") is None:
        return "—"
    return f"{r['mismatches']}/{r['samples']}"


COLUMNS = [  # header, IP getter/agent getter share the same key
    ("mismatches", lambda r: mismatch_text(r)),
    ("precision bits", lambda r: fmt(r.get("precision"), 2)),
    ("cycles/sample", lambda r: fmt(r.get("cycles"), 3)),
    ("latency", lambda r: fmt(r.get("latency"))),
    ("LUT", lambda r: fmt(r.get("lut"))),
    ("DSP", lambda r: fmt(r.get("dsp"))),
    ("RAM", lambda r: fmt(r.get("ram"))),
    ("Fmax MHz", lambda r: fmt(r.get("fmax"), 1)),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("batch", type=Path, help="a convert.py output folder holding conversion_*/")
    parser.add_argument("--no-write", action="store_true", help="print only; don't write <batch>/vivado_ip_compare.md")
    args = parser.parse_args()

    conversions = sorted(p for p in args.batch.glob("conversion_*") if p.is_dir())
    if not conversions:
        raise SystemExit(f"no conversion_*/ folders in {args.batch}")

    header = ["project"]
    for name, _ in COLUMNS:
        header += [f"{name} IP", f"{name} agent"]
    header += ["evals", "weighted tokens", "agent s"]
    rows, notes = [], []
    for conversion in conversions:
        agent = agent_result(conversion)
        if agent is None:
            notes.append(f"{conversion.name}: no evaluations recorded")
            continue
        name = agent["project"]
        ip = ip_baseline(name)
        if not ip:
            notes.append(f"{name}: no IP baseline in {BASELINE}")
        mark = "*" if agent["provisional"] else ""
        row = [f"{name}{mark}"]
        for _, get in COLUMNS:
            row += [get(ip) if ip else "—", get(agent)]
        row += [str(agent["evaluations"]), fmt(agent.get("tokens")), fmt(agent.get("seconds"))]
        rows.append(row)
        if agent["provisional"]:
            notes.append(f"{name}: no closing original-reference {' or '.join(agent['provisional'])}; "
                         f"showing the last recorded measurement (run status: {agent.get('status')})")
        if agent.get("timing_stage") and agent["timing_stage"] != "routed":
            notes.append(f"{name}: agent Fmax is a {agent['timing_stage']}, not routed")

    # Terminal: fixed-width columns.
    names = ["project"] + ["IP", "agent"] * len(COLUMNS) + ["evals", "tokens", "agent s"]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(names)]
    for k, (name, _) in enumerate(COLUMNS):  # widen a pair so its group title fits
        short = len(name) - (widths[1 + 2 * k] + widths[2 + 2 * k] + 3)
        if short > 0:
            widths[1 + 2 * k] += short // 2
            widths[2 + 2 * k] += short - short // 2
    group = ["".ljust(widths[0])]
    for k, (name, _) in enumerate(COLUMNS):
        group.append(name.center(widths[1 + 2 * k] + widths[2 + 2 * k] + 3))
    print(" | ".join(group).rstrip())
    print(" | ".join([names[0].ljust(widths[0])] + [h.rjust(widths[i]) for i, h in enumerate(names) if i]))
    print("-+-".join("-" * w for w in widths))
    for r in rows:
        print(" | ".join([r[0].ljust(widths[0])] + [c.rjust(widths[i + 1]) for i, c in enumerate(r[1:])]))
    for note in notes:
        print(f"* {note}" if not note.startswith(("no ", "conversion")) else note)

    if not args.no_write:
        md = [f"# {args.batch.name}: agent vs Vivado IP", "",
              "Each metric is shown IP | agent. IP = the Xilinx core's routed netlist "
              "(`Projects/vivado_match/_ip/results`); agent = closing original-reference evaluation.", "",
              "| " + " | ".join(header) + " |",
              "|" + "|".join("---" if i == 0 else "--:" for i in range(len(header))) + "|"]
        md += ["| " + " | ".join(r) + " |" for r in rows]
        if notes:
            md += [""] + [f"- {n}" for n in notes]
        out = args.batch / "vivado_ip_compare.md"
        out.write_text("\n".join(md) + "\n")
        print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
