#!/usr/bin/env python3
"""Build, generate and prove the vivado_match projects.

Every entry of catalog.py is one Vivado IP configuration and one harness
project.  The project folder (``vivado_match/<name>/``) holds only the Python
reference (main.py, copied from models/<family>.py) and params.yaml; it never
names the IP, so an agent converting it cannot just regenerate the core.

    python vm.py projects [NAME...]   write the project folders
    python vm.py ip       [NAME...]   generate each IP in Vivado: OOC synthesis,
                                      funcsim netlist, AXI-Stream wrapper
    python vm.py wrap     [NAME...]   rewrite wrappers from already generated netlists
    python vm.py prove    [NAME...]   run sim.py on the IP against the Python
    python vm.py synth    [NAME...]   run synth.py --implement on the IP
    python vm.py report               results.md from the recorded runs
    python vm.py list                 catalog names, one per line

NAME may be a glob (``cordic_*``).  Golden designs live in golden/<name>/rtl
(the netlist ip.v plus the wrapper vrp_top.v), laid out like a conversion
directory so sim.py and synth.py measure them exactly as they measure agents.
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SUITE = HERE.parent
REPO = SUITE.parent.parent
GOLDEN = HERE / "golden"
WORK = HERE / "work"
RESULTS = HERE / "results"
PART = "xc7z010clg400-1"
VIVADO_SHELL = "/home/work/Projects/pluto/scripts/vivado-shell"
VIVADO_SETUP = "/home/work/Projects/pluto/scripts/use-vivado"
VIVADO_VERSION = os.environ.get("VIVADO_VERSION", "2023.2")

sys.path.insert(0, str(HERE))
from catalog import ENTRIES  # noqa: E402

BY_NAME = {e.name: e for e in ENTRIES}


def select(patterns: list[str]):
    if not patterns:
        return list(ENTRIES)
    chosen = [e for e in ENTRIES if any(fnmatch.fnmatchcase(e.name, p) for p in patterns)]
    if not chosen:
        raise SystemExit(f"no catalog entry matches {patterns}")
    return chosen


# ---------------------------------------------------------------- projects

def write_project(entry) -> None:
    folder = SUITE / entry.name
    folder.mkdir(parents=True, exist_ok=True)
    source = (HERE / "models" / f"{entry.family}.py").read_text()
    (folder / "main.py").write_text(source)
    params = {"part": PART, **entry.params}
    params.setdefault("target", {"frequency": 100_000_000})
    params.setdefault("sim_samples", 4096)
    (folder / "params.yaml").write_text(yaml.safe_dump(params, sort_keys=False, width=100))


def cmd_projects(args) -> None:
    entries = select(args.names)
    for entry in entries:
        write_project(entry)
    names = sorted(e.name for e in ENTRIES if (SUITE / e.name / "main.py").exists())
    (SUITE / "list.txt").write_text("".join(f"{n}\n" for n in names))
    print(f"wrote {len(entries)} project folders; list.txt has {len(names)}")


# ---------------------------------------------------------------- vivado ip

def tcl_value(value) -> str:
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return "{" + text + "}"


def ip_tcl(entry, work: Path) -> str:
    config = " ".join(f"CONFIG.{k} {tcl_value(v)}" for k, v in entry.config.items())
    files = "".join(f"file copy -force {{{HERE / 'coe' / f}}} {{{work}}}\n" for f in entry.files)
    return f"""set_param general.maxThreads 2
create_project -in_memory -part {PART}
file mkdir {{{work}/ip}}
{files}create_ip -vlnv {entry.vlnv} -module_name ip_{entry.name} -dir {{{work}/ip}}
set_property -dict [list {config}] [get_ips ip_{entry.name}]
report_property [get_ips ip_{entry.name}] -file {{{work}/ip_config.txt}}
generate_target {{synthesis}} [get_ips ip_{entry.name}]
synth_design -top ip_{entry.name} -part {PART} -mode out_of_context
write_verilog -force -mode funcsim {{{work}/ip.v}}
report_utilization -file {{{work}/ip_utilization.rpt}}
puts VM_DONE
"""


def vivado(script: Path, cwd: Path) -> subprocess.CompletedProcess:
    inner = (f"source {VIVADO_SETUP} {VIVADO_VERSION} >/dev/null || exit 2; cd {cwd} && "
             f"exec vivado -nojournal -nolog -mode batch -source {script}")
    return subprocess.run([VIVADO_SHELL, "-lc", inner], text=True, capture_output=True)


def generate_ip(entry) -> str:
    work = WORK / entry.name
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    script = work / "gen.tcl"
    script.write_text(ip_tcl(entry, work))
    started = time.time()
    run = vivado(script, work)
    (work / "vivado.log").write_text(run.stdout + run.stderr)
    if "VM_DONE" not in run.stdout or not (work / "ip.v").exists():
        errors = [l for l in (run.stdout + run.stderr).splitlines() if l.startswith("ERROR")]
        return f"{entry.name}: FAILED {' | '.join(errors[:3]) or 'see ' + str(work / 'vivado.log')}"
    try:
        install(entry)
    except (ValueError, KeyError, StopIteration) as error:
        return f"{entry.name}: netlist ok, WRAPPER FAILED {error!r}"
    return f"{entry.name}: ok ({time.time() - started:.0f}s)"


def install(entry) -> None:
    """Copy the generated netlist into golden/<name>/rtl and write its wrapper."""
    work = WORK / entry.name
    rtl = GOLDEN / entry.name / "rtl"
    rtl.mkdir(parents=True, exist_ok=True)
    netlist = (work / "ip.v").read_text()
    # Netlists are Verilog-2005: some (CIC) name nets `int`, a keyword in the
    # SystemVerilog mode sim.py compiles with, encrypted parts included.
    # funcsim netlists carry (* NotValidForBitStream *), which synth_design
    # refuses; the netlist itself is the synthesized IP, so drop the marker to
    # let synth.py measure it like any other RTL.
    netlist = netlist.replace("(* NotValidForBitStream *)", "")
    (rtl / "ip.v").write_text('`begin_keywords "1364-2005"\n' + netlist + '\n`end_keywords\n')
    ports = netlist_ports(netlist, f"ip_{entry.name}")
    (rtl / "vrp_top.v").write_text(entry.wrap.verilog(f"ip_{entry.name}", ports, entry))
    shutil.copy2(work / "ip_config.txt", rtl.parent / "ip_config.txt")
    shutil.copy2(work / "ip_utilization.rpt", rtl.parent / "ip_utilization.rpt")


def cmd_wrap(args) -> None:
    for entry in select(args.names):
        try:
            install(entry)
            print(f"{entry.name}: wrapper written")
        except Exception as error:  # report every entry, not just the first failure
            print(f"{entry.name}: WRAPPER FAILED {error!r}")


def netlist_ports(text: str, module: str) -> dict[str, tuple[str, int]]:
    """{port: (direction, width)} of the netlist's top module."""
    start = text.index(f"module {module}")
    body = text[start:text.index("endmodule", start)]
    ports = {}
    for direction, msb, name in re.findall(r"\b(input|output)\s*(?:\[(\d+):0\])?\s*(\w+)\s*;", body):
        ports[name] = (direction, int(msb) + 1 if msb else 1)
    return ports


def cmd_ip(args) -> None:
    entries = select(args.names)
    with futures.ThreadPoolExecutor(args.jobs) as pool:
        for line in pool.map(generate_ip, entries):
            print(line, flush=True)


# ---------------------------------------------------------------- prove / synth

def project_and_golden(entry) -> tuple[Path, Path]:
    return SUITE / entry.name, GOLDEN / entry.name


def run_tool(entry, tool: str, extra: list[str]) -> dict:
    project, golden = project_and_golden(entry)
    if not (golden / "rtl" / "vrp_top.v").exists():
        return {"name": entry.name, "tool": tool, "error": "no golden netlist (run vm.py ip)"}
    if tool == "sim":
        argv = [sys.executable, str(REPO / "sim.py"), str(golden), str(project), *extra]
    else:
        argv = [sys.executable, str(REPO / "synth.py"), str(golden), "--project", str(project),
                "--implement", *extra]
    started = time.time()
    run = subprocess.run(argv, cwd=REPO, text=True, capture_output=True)
    record = {"name": entry.name, "tool": tool, "returncode": run.returncode,
              "seconds": round(time.time() - started, 1), "when": time.strftime("%Y-%m-%d %H:%M:%S")}
    (golden / f"{tool}.log").write_text(run.stdout + run.stderr)
    for line in run.stdout.splitlines():
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            record[key.strip()] = value.strip()
    if tool == "sim" and (golden / "IO" / "errors.json").exists():
        errors = json.loads((golden / "IO" / "errors.json").read_text())
        record["measurements"] = errors["measurements"]
        record["seed"] = errors["seed"]
    if run.returncode:
        record["error"] = (run.stderr.strip().splitlines() or ["?"])[-1]
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{entry.name}.{tool}.json").write_text(json.dumps(record, indent=1) + "\n")
    return record


def summary(record: dict) -> str:
    if record.get("error"):
        return f"{record['name']}: {record['tool']} ERROR {record['error']}"
    if record["tool"] == "sim":
        m = record.get("measurements", {})
        mism = sum(v["mismatches"] for v in m.values())
        total = sum(v["samples"] for v in m.values())
        return (f"{record['name']}: {mism}/{total} mismatches, precision {record.get('bits of precision')}, "
                f"throughput {record.get('throughput')}, latency {record.get('latency')}")
    return (f"{record['name']}: LUT {record.get('LUT')}, DSP {record.get('DSP')}, RAM {record.get('RAM')}, "
            f"Fmax {record.get('Fmax')}")


def cmd_tool(args, tool: str) -> None:
    entries = select(args.names)
    extra = list(args.extra or [])
    with futures.ThreadPoolExecutor(args.jobs) as pool:
        for record in pool.map(lambda e: run_tool(e, tool, extra), entries):
            print(summary(record), flush=True)


# ---------------------------------------------------------------- report

def load(name: str, tool: str) -> dict:
    path = RESULTS / f"{name}.{tool}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def cmd_report(args) -> None:
    rows = ["| project | IP core | mismatches / output values | throughput (cycles/sample) "
            "| latency (cycles) | LUT | DSP | RAM | Fmax (routed) |",
            "|---|---|---|---|---|---|---|---|---|"]
    for entry in ENTRIES:
        sim, syn = load(entry.name, "sim"), load(entry.name, "synth")
        if sim.get("measurements"):
            m = sim["measurements"]
            exact = f"{sum(v['mismatches'] for v in m.values())} / {sum(v['samples'] for v in m.values())}"
        else:
            exact = sim.get("error", "not run")
        first = lambda s: s.split()[0] if s else ""
        rows.append(f"| {entry.name} | {entry.vlnv.split(':')[2]} {entry.vlnv.split(':')[3]} | {exact} "
                    f"| {sim.get('throughput', '').split(' ')[0]} | {first(sim.get('latency', ''))} "
                    f"| {first(syn.get('LUT', ''))} | {first(syn.get('DSP', ''))} "
                    f"| {first(syn.get('RAM', ''))} | {syn.get('Fmax', syn.get('error', ''))} |")
    text = ("# Vivado IP baseline\n\nGenerated by `python _ip/vm.py report` from `_ip/results/`. "
            "Every row is the Xilinx IP itself (its post-synthesis simulation netlist plus the "
            "AXI-Stream wrapper in golden/<name>/rtl), measured by sim.py against the project's "
            "Python reference and by synth.py --implement. LUT/DSP/RAM include the wrapper.\n\n"
            + "\n".join(rows) + "\n")
    (HERE / "results.md").write_text(text)
    print(text)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("projects", "ip", "wrap", "prove", "synth"):
        p = sub.add_parser(name)
        p.add_argument("names", nargs="*")
        p.add_argument("-j", "--jobs", type=int, default={"ip": 6, "synth": 4}.get(name, 8))
        if name in ("prove", "synth"):
            p.add_argument("--extra", nargs=argparse.REMAINDER, help="arguments passed to sim.py/synth.py")
    sub.add_parser("report")
    sub.add_parser("list")
    args = parser.parse_args()
    if args.command == "projects":
        cmd_projects(args)
    elif args.command == "ip":
        cmd_ip(args)
    elif args.command == "wrap":
        cmd_wrap(args)
    elif args.command == "prove":
        cmd_tool(args, "sim")
    elif args.command == "synth":
        cmd_tool(args, "synth")
    elif args.command == "report":
        cmd_report(args)
    else:
        print("\n".join(e.name for e in ENTRIES))


if __name__ == "__main__":
    main()
