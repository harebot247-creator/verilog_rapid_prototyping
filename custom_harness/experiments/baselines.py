#!/usr/bin/env python3
"""Other coding harnesses (Claude Code, Qwen Code, Codex) on the local model.

    custom_harness/experiments/baselines.sh --slots 6                  # until Ctrl-C
    custom_harness/experiments/baselines.sh --slots 6 --projects 10    # 10 projects x every harness
    custom_harness/experiments/baselines.sh --slots 3 --harnesses qwen codex --project accum_s16_out32

Each project is converted by every harness given, so the harnesses are compared
on the same problems. Projects are drawn like the optimizer's (optimize.yaml
suites and size_mix) unless named with --project.

Slots: this script reserves --slots llama-server slots (custom_harness/slots.py)
and never runs more than that many conversions at once; the optimizer
(optimize.sh) takes every slot left. Each run owns one slot for its whole life:
it claims the slot (an flock held by its own process) and the proxy sends all of
its requests with that id_slot (Claude Code's are bridged; see anthropic_bridge.py).
When the optimizer is holding slots this script needs, runs wait for them: the
optimizer stops launching into reserved slots, so they free as its runs end.

Every harness sees its slot's whole context as its window (Codex
model_context_window, Claude Code CLAUDE_CODE_MAX_CONTEXT_TOKENS, Qwen Code
contextWindowSize) and compacts against it with its own policy. Time and output
token limits are the optimizer's (optimize.yaml kill:).

Results go to conversion_baselines_NNN/: runs/<n>_<project>_<harness>/ with a
baseline.json (settings and measurements, outcomes.py), logs/, report.md.
Ctrl-C stops every run. Runs on the system python (no venv needed).
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from custom_harness import slots as slot_claims  # noqa: E402
from custom_harness import prefix_cache  # noqa: E402
from custom_harness.experiments import optimize, outcomes  # noqa: E402

HARNESSES = ("claude", "qwen", "codex")
RECORD = "baseline.json"
PREFIX = "conversion_baselines"


def prefix_summary(record: dict) -> str:
    """What the proxy did with the run's prompt-prefix checkpoint (prefix_cache.py)."""
    try:
        state = json.loads((ROOT / record["folder"] / prefix_cache.MARKER).read_text())
    except (OSError, ValueError, KeyError):
        return "-"
    action = state.get("action", "none")
    return f"{action} {state['prefix_tokens']} tok" if state.get("prefix_tokens") else action


def server_layout(upstream: str) -> tuple[int, int]:
    """(slots, context per slot) from /props; refuses a -kvu server."""
    probe = optimize.Optimizer.__new__(optimize.Optimizer)
    probe.config = {"server": {"upstream": upstream}}
    while not probe.read_server():
        print("[baselines] llama-server not answering; retrying in 30 s", flush=True)
        time.sleep(30)
    return probe.server_slots, probe.slot_ctx


def new_batch() -> Path:
    numbers = [int(path.name.rsplit("_", 1)[1]) for path in ROOT.glob(f"{PREFIX}_[0-9]*")]
    batch = ROOT / f"{PREFIX}_{max(numbers, default=-1) + 1:03d}"
    for sub in ("runs", "logs"):
        (batch / sub).mkdir(parents=True)
    import convert
    for name in (*convert.SOURCES, "custom_harness/experiments/baselines.py",
                 "custom_harness/experiments/outcomes.py", "custom_harness/experiments/optimize.yaml"):
        target = batch / "harness_sources" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    return batch


class Baselines:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.config = yaml.safe_load(args.config.read_text())
        projects = {p.name: p for p in optimize.load_projects(self.config)}
        if args.project:
            missing = [name for name in args.project if name not in projects]
            if missing:
                raise SystemExit(f"unknown projects: {', '.join(missing)}")
            self.order = [projects[name] for name in args.project]
        else:
            self.order = None
        self.projects = projects
        self.rng = random.Random(args.seed)
        self.queue: list[tuple[optimize.Project, str]] = []
        self.projects_queued = 0
        self.running: list[dict] = []
        self.finished: list[dict] = []
        self.batch: Path | None = None
        self.reservation: Path | None = None

    # ------------------------------------------------------------ queue
    def next_project(self) -> optimize.Project | None:
        limit = self.args.projects if self.args.projects is not None else (
            len(self.order) if self.order else None)
        if limit is not None and self.projects_queued >= limit:
            return None
        if self.order:
            project = self.order[self.projects_queued % len(self.order)]
        else:
            mix = self.config["size_mix"]
            present = {p.size for p in self.projects.values()}
            classes = [name for name in mix if name in present]
            size = self.rng.choices(classes, [mix[name] for name in classes])[0]
            project = self.rng.choice([p for p in self.projects.values() if p.size == size])
        self.projects_queued += 1
        return project

    def refill_queue(self) -> None:
        if not self.queue:
            project = self.next_project()
            if project is not None:
                self.queue = [(project, harness) for harness in self.args.harnesses]

    # ------------------------------------------------------------ runs
    def launch(self, project: optimize.Project, harness: str) -> bool:
        claimed = slot_claims.claim(self.server_slots)
        if claimed is None:
            return False
        slot, claim_fd = claimed
        index = len(list((self.batch / "runs").iterdir()))
        name = f"{index:04d}_{project.name}_{harness}"
        folder = self.batch / "runs" / name
        folder.mkdir()
        # Opt the run in to prompt-prefix checkpoints: the proxy restores (or, the
        # first time a harness version runs, builds) its shared prefix before the
        # first request, and writes what it did back into this file.
        (folder / prefix_cache.MARKER).write_text(json.dumps({"harness": harness}) + "\n")
        seconds, out_tokens = optimize.kill_limits(project, self.config)
        proxy = f"http://127.0.0.1:{self.config['server']['proxy_port']}"
        endpoint = f"{proxy}/run/{folder.relative_to(ROOT)}/slot/{slot}/-"
        command = [self.config["python"], str(self.batch / "harness_sources" / "convert.py"),
                   "-m", f"{harness}:local", "-i", str(project.path), "-o", str(folder),
                   "--endpoint", endpoint, "--context-window", str(self.slot_ctx),
                   "--time-limit", str(seconds), "--token-budget", str(out_tokens),
                   "--token-weights", "0", "1", "0"]
        toolchain = ROOT / ".toolchain_slots"
        toolchain.mkdir(exist_ok=True)
        environment = {**os.environ, "VRP_TOOLCHAIN_SLOTS": f"{toolchain}:{self.config['toolchain_jobs']}"}
        environment.pop("LD_LIBRARY_PATH", None)
        console = (self.batch / "logs" / f"{name}.log").open("w")
        try:
            process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=console,
                                       stderr=subprocess.STDOUT, env=environment, start_new_session=True,
                                       pass_fds=(claim_fd,))
        finally:
            os.close(claim_fd)  # the run's process holds the slot's claim alone
            console.close()
        record = {"harness": harness, "project": project.name, "project_size": project.size,
                  "folder": str(folder.relative_to(ROOT)),
                  "project_features": project.features, "slot": slot, "server_slots": self.server_slots,
                  "context_window": self.slot_ctx, "kill_seconds": seconds, "kill_output_tokens": out_tokens,
                  "command": command, "pid": process.pid, "status": "running",
                  "started_utc": datetime.now(timezone.utc).isoformat()}
        (folder / RECORD).write_text(json.dumps(record, indent=2) + "\n")
        self.running.append({"folder": folder, "process": process, "record": record})
        print(f"[baselines] launched {name} on slot {slot}, limit {seconds / 3600:.1f} h", flush=True)
        return True

    def reap(self) -> None:
        for run in list(self.running):
            if run["process"].poll() is None:
                continue
            self.running.remove(run)
            folder, record = run["folder"], run["record"]
            found = outcomes.measure(folder, record["server_slots"], self.config["cost"])
            record.update(exit=run["process"].returncode, finished_utc=datetime.now(timezone.utc).isoformat(),
                          outcome=found, status="finished")
            infrastructure = optimize.infrastructure_failure(folder)
            if found.get("status") is None:
                record.update(status="lost", lost_because="no run.json: killed from outside")
            elif found.get("status") in optimize.INFRASTRUCTURE_ENDINGS or infrastructure:
                record.update(status="lost", lost_because=infrastructure or found.get("status"))
            (folder / RECORD).write_text(json.dumps(record, indent=2, default=str) + "\n")
            self.finished.append(record)
            print(f"[baselines] finished {folder.name}: {record['status']}, accuracy "
                  f"{found['accuracy_bits']:.1f} bits, resources {found.get('resource_pct', float('nan')):.2f}%, "
                  f"cost {found['cost_seconds']:.0f} s ({found.get('status')})", flush=True)
            self.report()

    def report(self) -> None:
        lines = ["# Baselines on the local model", "",
                 f"Batch {self.batch.name}: {', '.join(self.args.harnesses)} on {self.args.slots} reserved "
                 f"slots of {self.server_slots} ({self.slot_ctx} tokens each). Accuracy: bits (exact = "
                 f"output bits + {outcomes.EXACT_BONUS}); resources: LUT+FF+BRAM+DSP % of the device; cost: "
                 "ensemble server-seconds (outcomes.py).", "",
                 "| run | harness | project | accuracy bits | exact | cycles/sample | resources % | cost s | "
                 "generated tok | prefix cache | ending | status |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for record in sorted(self.finished, key=lambda r: (r["project"], r["harness"])):
            found = record["outcome"]
            lines.append(f"| {record['started_utc'][:16]} | {record['harness']} | {record['project']} | "
                         f"{found['accuracy_bits']:.1f} | {found.get('exact')} | {found.get('cycles_per_sample')} | "
                         f"{found.get('resource_pct', float('nan')):.2f} | {found['cost_seconds']:.0f} | "
                         f"{found.get('generated_tokens')} | {prefix_summary(record)} | {found.get('status')} | "
                         f"{record['status']} |")
        lines += ["", f"## Running: {len(self.running)}", ""]
        lines += [f"- {run['folder'].name}: slot {run['record']['slot']}" for run in self.running]
        (self.batch / "report.md").write_text("\n".join(lines) + "\n")

    # ------------------------------------------------------------ main loop
    def run(self) -> None:
        self.server_slots, self.slot_ctx = server_layout(self.config["server"]["upstream"])
        if self.args.slots > self.server_slots:
            raise SystemExit(f"--slots {self.args.slots} is more than the server's {self.server_slots}")
        self.reservation = slot_claims.reserve(self.args.slots)
        optimize.proxy_ready(self.config, len(slot_claims.busy(self.server_slots)))
        self.batch = new_batch()
        print(f"[baselines] batch {self.batch.name}: {self.args.slots} of {self.server_slots} slots reserved "
              f"({self.slot_ctx} tokens each); harnesses {', '.join(self.args.harnesses)}", flush=True)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, self.shutdown)
        waiting_since = None
        while True:
            self.reap()
            self.refill_queue()
            if not self.queue and not self.running:
                break
            while self.queue and len(self.running) < self.args.slots:
                if not self.launch(*self.queue[0]):
                    if waiting_since is None:
                        waiting_since = time.time()
                        print("[baselines] waiting for a free slot (the optimizer leaves reserved slots "
                              "as its runs end)", flush=True)
                    break
                waiting_since = None
                self.queue.pop(0)
                self.refill_queue()
            time.sleep(10)
        self.report()
        slot_claims.release(self.reservation)
        print(f"[baselines] done: {self.batch / 'report.md'}", flush=True)

    def shutdown(self, *_):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        print(f"[baselines] stopping {len(self.running)} runs", flush=True)
        pids = [pid for run in self.running for pid in optimize.process_tree(run["process"].pid)]
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in pids:
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            deadline = time.monotonic() + 3
            while sig == signal.SIGTERM and time.monotonic() < deadline and any(optimize.alive(p) for p in pids):
                time.sleep(0.2)
        for run in self.running:
            run["record"].update(status="lost", lost_because="baselines.sh stopped")
            (run["folder"] / RECORD).write_text(json.dumps(run["record"], indent=2, default=str) + "\n")
        if self.reservation:
            slot_claims.release(self.reservation)
        os._exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--slots", type=int, required=True,
                        help="llama-server slots to reserve; at most this many conversions at once")
    parser.add_argument("--harnesses", nargs="+", default=list(HARNESSES), choices=HARNESSES)
    parser.add_argument("--projects", type=int, help="stop after this many projects (default: until Ctrl-C, "
                                                     "or once through --project)")
    parser.add_argument("--project", action="append", help="a project by name (repeatable); default: drawn "
                                                           "like the optimizer's")
    parser.add_argument("--seed", type=int, default=int(time.time()))
    parser.add_argument("--config", type=Path, default=optimize.CONFIG,
                        help="server, project and limit settings (default: optimize.yaml)")
    args = parser.parse_args()
    if args.slots < 1:
        raise SystemExit("--slots must be at least 1")
    Baselines(args).run()


if __name__ == "__main__":
    main()
