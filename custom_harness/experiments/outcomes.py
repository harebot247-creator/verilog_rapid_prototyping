"""One finished run folder -> the optimizer's three measurements.

accuracy_bits   bits of precision of the final simulation (higher is better).
                Bit-exact counts as output bits + EXACT_BONUS, so exact beats
                every inexact result of the same width, and a run with no valid
                simulation scores 0. Precision itself stays continuous.
resource_pct    LUT% + FF% + BRAM% + DSP% of the device, from the final
                synthesis (the routed reference check when there is one).
cost_seconds    "ensemble server-seconds": how much of the shared llama-server
                the run consumed, i.e. how many seconds of a fully loaded server
                one run costs when many copies of it fill the slots. Computed
                from token counts, never from wall time (which depends on load):

  per request   prompt_n / prefill_rate                    prefill runs alone and
                                                           stalls every other slot
              + predicted_n * (step * share + k * L)       decode: a share of each
                                                           batched step, plus the
                                                           attention over this
                                                           conversation's L tokens
  per run       + tool_seconds * step_share_of_memory      KV held while sim/synth run

  share = 1 / slots: a run owns one of the server's slots (no -kvu: each slot
  holds a fixed n_ctx, so a run never takes KV space from another).

The constants live in optimize.yaml (cost:). The components are recorded
separately as well, so nothing is lost by combining them.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import yaml

EXACT_BONUS = 3
# xc7z010 capacities, for records that predate synth printing them.
CAPACITY = {"lut": 17600, "ff": 35200, "dsp": 80, "ram": 60}
DEFAULT_COST = {"prefill_tokens_per_second": 409.0, "decode_step_seconds": 0.674,
                "decode_seconds_per_context_token": 3e-6, "slots": 64}


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    try:
        with path.open() as stream:
            for line in stream:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return rows


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def output_bits(conversion: Path) -> int | None:
    for candidate in (conversion / "python" / "params.yaml",):
        try:
            params = yaml.safe_load(candidate.read_text()) or {}
        except (OSError, ValueError):
            continue
        output = params.get("output")
        if isinstance(output, dict) and output.get("bits"):
            return int(output["bits"])
        if params.get("bits"):
            return int(params["bits"])
    return None


def final_row(rows: list[dict], tool: str, accept) -> dict | None:
    """The original-reference check if it measured, else the agent's last good one."""
    ok = [row for row in rows if row.get("tool") == tool and row.get("exit") == 0 and accept(row)]
    original = [row for row in ok if row.get("reference") == "original"]
    return (original or ok or [None])[-1]


def accuracy(conversion: Path, rows: list[dict]) -> dict:
    plain = lambda row: not any(arg in (row.get("args") or []) for arg in ("--drain-stall", "--rate"))
    sim = final_row(rows, "sim", plain)
    bits = output_bits(conversion)
    if sim is None:
        return {"accuracy_bits": 0.0, "exact": False, "output_bits": bits, "sim_valid": False}
    if sim.get("exact"):
        value = float((bits or 0) + EXACT_BONUS)
    else:
        value = max(0.0, float(sim.get("precision_bits") or 0.0))
    return {"accuracy_bits": value, "exact": bool(sim.get("exact")), "output_bits": bits,
            "precision_bits": sim.get("precision_bits"), "sim_valid": True,
            "cycles_per_sample": sim.get("cycles_per_sample"), "latency_cycles": sim.get("latency_cycles"),
            "sim_reference": sim.get("reference")}


def report_ff(conversion: Path) -> int | None:
    """Registers from the last synthesis report (records before synth printed FF)."""
    try:
        report = (conversion / "synthesis" / "utilization.rpt").read_text(errors="replace")
    except OSError:
        return None
    for line in report.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[0] in ("Slice Registers", "CLB Registers"):
            try:
                return int(cells[1])
            except ValueError:
                return None
    return None


def resources(conversion: Path, rows: list[dict]) -> dict:
    synth = final_row(rows, "synth", lambda row: row.get("lut") is not None)
    if synth is None:
        return {"synth_valid": False}
    found = {"synth_valid": True, "synth_reference": synth.get("reference"),
             "fmax_mhz": synth.get("fmax_mhz"), "timing_stage": synth.get("timing_stage")}
    total = 0.0
    for name in ("lut", "ff", "dsp", "ram"):
        used = synth.get(name)
        if used is None and name == "ff":
            used = report_ff(conversion)
        if used is None:
            found["resource_incomplete"] = True
            continue
        capacity = synth.get(f"{name}_available") or CAPACITY[name]
        found[name] = used
        found[f"{name}_pct"] = 100.0 * used / capacity
        total += found[f"{name}_pct"]
    found["resource_pct"] = total
    return found


def requests(conversion: Path) -> tuple[list[dict], str]:
    """(prompt_new, cached, generated) per model request, from the proxy record
    when there is one, else from the custom harness's own events."""
    out = []
    for row in read_jsonl(conversion / "llm_requests.jsonl"):
        timings, usage = row.get("timings") or {}, row.get("usage") or {}
        if "prompt_n" in timings:
            out.append((timings["prompt_n"], timings.get("cache_n", 0), timings.get("predicted_n", 0)))
        elif usage:
            cached = (usage.get("cache_read_input_tokens")
                      or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                      or (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
            if "prompt_tokens" in usage:
                new = usage["prompt_tokens"] - cached
            elif "cache_read_input_tokens" in usage:  # Anthropic: input_tokens excludes cache
                new = usage.get("input_tokens", 0)
            else:
                new = usage.get("input_tokens", 0) - cached
            out.append((max(0, new), cached, usage.get("completion_tokens", usage.get("output_tokens", 0))))
    if out:
        return out, "llm_requests.jsonl"
    for event in read_jsonl(conversion / "agent_events.jsonl"):
        message = event.get("message") or {}
        timings = message.get("timings") or {}
        if message.get("type") == "response" and "prompt_n" in timings:
            out.append((timings["prompt_n"], timings.get("cache_n", 0), timings.get("predicted_n", 0)))
    return out, "agent_events.jsonl" if out else "none"


def tool_seconds(conversion: Path, rows: list[dict]) -> float:
    seconds = sum(row.get("seconds") or 0 for row in rows if row.get("reference") != "original")
    seconds += sum(row.get("seconds") or 0 for row in read_jsonl(conversion / "vivado_commands.jsonl"))
    return float(seconds)


def cost(conversion: Path, rows: list[dict], slots: int | None = None, constants: dict | None = None) -> dict:
    """slots: the server's slot count when the run ran (default: constants' slots)."""
    c = {**DEFAULT_COST, **(constants or {})}
    share = 1 / (slots or c["slots"])
    prefill = decode = attention = 0.0
    totals = {"prompt_tokens": 0, "cached_tokens": 0, "generated_tokens": 0}
    calls, source = requests(conversion)
    for new, cached, generated in calls:
        prefill += new / c["prefill_tokens_per_second"]
        decode += generated * c["decode_step_seconds"] * share
        attention += generated * c["decode_seconds_per_context_token"] * (cached + new + generated / 2)
        totals["prompt_tokens"] += new
        totals["cached_tokens"] += cached
        totals["generated_tokens"] += generated
    holding = tool_seconds(conversion, rows) * share
    total = prefill + decode + attention + holding
    return {"cost_seconds": total, "cost_prefill_seconds": prefill, "cost_decode_seconds": decode,
            "cost_attention_seconds": attention, "cost_tool_holding_seconds": holding,
            "cost_share": share, "requests": len(calls), "request_source": source, **totals}


def measure(conversion: Path, slots: int | None = None, constants: dict | None = None) -> dict:
    """All measurements of one run folder (finished or killed). slots: the server's
    slot count while it ran."""
    rows = read_jsonl(conversion / "evald.jsonl")
    run = read_json(conversion / "run.json")
    found = {"status": run.get("status"), "elapsed_seconds": run.get("elapsed_seconds"),
             "compactions": run.get("compactions"), "server_slots": slots}
    found.update(accuracy(conversion, rows))
    found.update(resources(conversion, rows))
    found.update(cost(conversion, rows, slots, constants))
    found["log10_cost"] = math.log10(max(found["cost_seconds"], 1e-3))
    if "resource_pct" in found:
        found["log10_resource_pct"] = math.log10(found["resource_pct"] + 0.01)
    return found
