#!/usr/bin/env python3
"""Continuous Ax optimizer for the local harness: keeps every server slot busy.

    custom_harness/experiments/optimize.sh            # run until Ctrl-C, which stops it and every run
    custom_harness/experiments/optimize.sh --dry-run  # check config, projects, history and Ax; launch nothing
    custom_harness/experiments/optimize.sh --report   # rewrite the Pareto report and exit

Problem: three objectives that cannot be traded against each other (accuracy
bits up, device resource % down, ensemble server-seconds down; outcomes.py),
~50 mixed parameters (space.py), very noisy evaluations, many projects, and
runs that finish one at a time while 63 others are still going. That is
asynchronous multi-objective Bayesian optimisation: Ax with qLogNEHVI, the
running runs passed as pending so new suggestions differ from them.

- Projects are not parameters: each launch draws a project (by size class,
  optimize.yaml size_mix), and the project's difficulty (log10 of Codex's output
  tokens) and output width enter the model as fixed context features, so the
  model separates "hard project" from "bad configuration".
- The harness epoch is a task parameter: older epochs' runs are fitted by a
  multi-task model that learns how well they predict the current epoch.
- The model is rebuilt from the run folders before every round of suggestions
  (space.from_run maps each run into today's space), so the run folders are the
  only state: restarting the optimizer loses nothing, and running runs it did not
  start (an earlier optimizer process) are adopted by PID.
- Until initial_trials local runs of the current epoch exist, configurations are
  drawn from space.py's initial distribution.
- Every harness reaches the server through custom_harness/proxy.py, which writes
  llm_requests.jsonl; cost is computed from that file the same way for all.
- One run per llama-server slot, pinned to it. The server runs without -kvu,
  so each slot owns a fixed context (its /props n_ctx); every run gets that
  whole context as its cap. Context size is not a parameter.
- Only the local harness runs here. Other harnesses on the same model run from
  experiments/baselines.sh, which reserves a number of slots; this optimizer
  takes all the slots left (custom_harness/slots.py: claims are flocks held by
  each run's process, so the two never give one slot to two runs).
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import evald  # noqa: E402
from custom_harness import slots as slot_claims  # noqa: E402
import llama_rate  # noqa: E402  (reads the server's command line)

# Run endings from the harness's early-kill guards (custom_harness/agent.py): scored as
# bad as counts, and each one logged to the batch's guard_kills.jsonl.
GUARD_KILLS = ("cache_miss", "runaway_output")
# Run endings that say nothing about the configuration: the server stopped working
# on the run's request (request_lost) or kept rejecting it (server_error). Such runs
# are marked lost and never fitted, like runs whose evaluator calls hit an
# infrastructure failure (evald.jsonl rows with "infrastructure": true).
INFRASTRUCTURE_ENDINGS = ("request_lost", "server_error")
from custom_harness.experiments import outcomes, references, space  # noqa: E402

# vivado_match catalog tiers -> optimize.yaml size classes
TIERS = {"small": "small", "hundreds": "medium", "thousands": "large"}

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "optimize.yaml"
RECORD = "optimizer.json"
FEATURES = ("project_difficulty", "project_output_bits")
EPOCH = "harness_epoch"


# ----------------------------------------------------------------- projects
@dataclass
class Project:
    name: str
    path: Path
    size: str
    expected_loc: float
    codex_tokens: float
    codex_reference: bool
    output_bits: int
    has_ip: bool

    @property
    def features(self) -> dict:
        return {"project_difficulty": round(math.log10(max(self.codex_tokens, 10)), 4),
                "project_output_bits": float(self.output_bits)}


def size_class(loc: float, sizes: dict) -> str:
    for name, spec in sizes.items():
        if loc < float(spec["below"]):
            return name
    return list(sizes)[-1]


def load_projects(config: dict) -> list[Project]:
    refs = references.table(config["codex_reference_batches"])
    estimate = references.tokens_for_loc(refs)
    projects, seen = [], set()
    for suite in config["suites"]:
        listing = ROOT / suite["file"]
        for line in listing.read_text().splitlines():
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            path = (listing.parent / entry).resolve()
            if path.name in seen or not (path / "params.yaml").is_file():
                continue
            seen.add(path.name)
            params = yaml.safe_load((path / "params.yaml").read_text()) or {}
            output = params.get("output") if isinstance(params.get("output"), dict) else {}
            bits = int(output.get("bits") or params.get("bits") or 16)
            ref = refs.get(path.name)
            entry = evald.catalog_entry(path)
            # The catalog's default tier is "small"; only an explicit larger tier
            # overrides the class from Codex's RTL size.
            tier = getattr(entry, "tier", "small")
            declared = suite.get("size") or (TIERS[tier] if tier in ("hundreds", "thousands") else None)
            if ref:
                loc, tokens = ref["loc"], ref["output_tokens"]
            else:
                loc = float(config["sizes"][declared]["loc"]) if declared else \
                    float(sorted(r["loc"] for r in refs.values())[len(refs) // 2])
                tokens = estimate(loc)
            projects.append(Project(path.name, path, declared or size_class(loc, config["sizes"]), loc,
                                    tokens, bool(ref), bits,
                                    (path.parent / "_ip" / "results.md").is_file()))
    if not projects:
        raise SystemExit("optimize.yaml suites list no projects")
    return projects


def kill_limits(project: Project, config: dict) -> tuple[float, float]:
    """(seconds, output tokens) after which a run is stopped."""
    kill = config["kill"]
    minutes = kill["minutes_base"] + kill["minutes_per_loc"] * project.expected_loc
    tokens = max(kill["min_output_tokens"], kill["output_token_factor"] * project.codex_tokens)
    return 60.0 * minutes, float(tokens)


# ----------------------------------------------------------------- history
@dataclass
class Run:
    folder: Path
    record: dict
    process: subprocess.Popen | None = None

    def alive(self) -> bool:
        if self.process is not None:
            return self.process.poll() is None
        pid = self.record.get("pid")
        if not pid:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        # A recycled PID would have to be a convert.py on this folder.
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except OSError:
            return False
        return str(self.folder) in command


def legacy_record(folder: Path, projects: dict[str, Project]) -> dict | None:
    """A run made before the optimizer (the overnight batch) as an optimizer record."""
    run = outcomes.read_json(folder / "run.json")
    settings = run.get("settings")
    if not settings or run.get("status") in (None, "interrupted"):
        return None  # killed mid-run: nothing finished to learn from
    if "no room left for compaction notes" in str(run.get("detail", "")):
        return None  # the epoch-1 compaction bug ended it, not the configuration
    project = next((p for name, p in projects.items() if folder.name.endswith(name)), None)
    if project is None:
        return None
    variant = {}
    if (folder / "variant.yaml").is_file():
        variant = yaml.safe_load((folder / "variant.yaml").read_text()) or {}
    variant.pop("local", None)
    return {"epoch": 1, "kind": "local", "harness": "local", "project": project.name,
            "variant": variant, "local": settings, "status": "finished", "legacy": True}


def load_history(config: dict, projects: dict[str, Project]) -> list[Run]:
    """Run folders the optimizer knows about: fitted, counted, adopted. With
    history_min_epoch, runs of older epochs are ignored entirely (a fresh start)."""
    runs = []
    excluded = {str(ROOT / name) for name in config.get("exclude_batches") or {}}
    min_epoch = config.get("history_min_epoch")
    for pattern in config["history"]:
        for name in sorted(glob.glob(str(ROOT / pattern))):
            folder = Path(name)
            if not folder.is_dir() or any(name.startswith(batch + "/") for batch in excluded):
                continue
            record = outcomes.read_json(folder / RECORD)
            if not record:
                record = legacy_record(folder, projects)
                if record is None:
                    continue
            if min_epoch is not None and record.get("epoch", 0) < min_epoch:
                continue
            runs.append(Run(folder, record))
    return runs


def measurements(run: Run, config: dict) -> dict:
    if "outcome" not in run.record:
        run.record["outcome"] = outcomes.measure(run.folder, run.record.get("server_slots"), config["cost"])
        if not run.record.get("legacy"):
            write_record(run)
    return run.record["outcome"]


def infrastructure_failure(folder: Path) -> str | None:
    """The first evaluator failure of the machinery rather than the design, if any."""
    for row in outcomes.read_jsonl(folder / "evald.jsonl"):
        if row.get("infrastructure"):
            return row.get("error") or "evaluator infrastructure failure"
    return None


def write_record(run: Run) -> None:
    saved = {key: value for key, value in run.record.items() if key != "legacy"}
    (run.folder / RECORD).write_text(json.dumps(saved, indent=2, default=str) + "\n")


# ----------------------------------------------------------------- Ax model
def quiet_ax() -> None:
    import torch
    torch.set_num_threads(2)
    warnings.filterwarnings("ignore")
    logging.getLogger("ax").setLevel(logging.ERROR)
    logging.disable(logging.WARNING)


def ax_parameters(epochs: list[int], projects: list[Project]):
    from ax import ChoiceParameterConfig, RangeParameterConfig
    configs = []
    for p in space.PARAMETERS:
        if p.kind in ("choice", "bool"):
            values = list(p.values)
            kind = "bool" if p.kind == "bool" else ("int" if isinstance(values[0], int) else "str")
            configs.append(ChoiceParameterConfig(name=p.name, values=values, parameter_type=kind,
                                                 is_ordered=p.ordered if p.kind == "choice" else None))
        else:
            configs.append(RangeParameterConfig(name=p.name, bounds=tuple(map(float, p.bounds))
                                                if p.kind == "float" else p.bounds,
                                                parameter_type=p.kind, scaling="log" if p.log else None))
    difficulty = [pr.features["project_difficulty"] for pr in projects]
    bits = [pr.output_bits for pr in projects]
    configs.append(RangeParameterConfig(name="project_difficulty", parameter_type="float",
                                        bounds=(min(difficulty) - 0.5, max(difficulty) + 0.5)))
    configs.append(RangeParameterConfig(name="project_output_bits", parameter_type="float",
                                        bounds=(min(bits) - 1.0, max(bits) + 1.0)))
    if len(epochs) > 1:
        configs.append(ChoiceParameterConfig(name=EPOCH, values=epochs, parameter_type="int",
                                             is_ordered=False))
    return configs


def build_client(config: dict, runs: list[Run], projects: dict[str, Project]):
    """A fresh Ax client fitted to every run that maps into today's space."""
    from ax import Client
    from ax.core.parameter import ChoiceParameter, ParameterType
    quiet_ax()
    current = config["epoch"]
    usable = []
    for run in runs:
        if run.record.get("kind") != "local" or run.record["project"] not in projects \
                or run.record.get("status") == "lost":
            continue
        params = space.from_run(run.record.get("variant") or {}, run.record.get("local") or {})
        if params is None:
            continue
        project = projects[run.record["project"]]
        usable.append((run, {**params, **project.features}))
    finished = sorted({run.record["epoch"] for run, _ in usable if not run.alive()})
    # A multi-task model needs data in the epoch it predicts. Until the current
    # epoch has finished runs, every epoch is pooled as if it were one.
    finished_epochs = finished if current in finished and len(finished) > 1 else [current]
    pooled = current not in finished
    client = Client()
    client.configure_experiment(parameters=ax_parameters(finished_epochs, list(projects.values())),
                                name=f"vrp_epoch{current}")
    if len(finished_epochs) > 1:
        client._experiment.search_space.update_parameter(ChoiceParameter(
            name=EPOCH, parameter_type=ParameterType.INT, values=finished_epochs, is_task=True,
            target_value=current, is_ordered=False, sort_values=True))
    objectives = config["objectives"]
    client.configure_optimization(
        objective=", ".join(("" if spec["goal"] == "max" else "-") + name
                            for name, spec in objectives.items()),
        outcome_constraints=[f"{name} {'>=' if spec['goal'] == 'max' else '<='} {spec['reference']}"
                             for name, spec in objectives.items()])
    client.configure_generation_strategy(initialization_budget=0,
                                         use_existing_trials_for_initialization=True)
    attached = 0
    for run, params in usable:
        if len(finished_epochs) > 1:
            if run.record["epoch"] not in finished_epochs:
                continue
            params = {**params, EPOCH: run.record["epoch"]}
        elif run.record["epoch"] != current and not pooled:
            continue
        index = client.attach_trial(params)
        attached += 1
        if run.alive():
            continue  # pending: suggestions avoid it
        found = measurements(run, config)
        # A run that never synthesized has unknown resources. Leaving it out
        # would hide configurations that break synthesis from the model, so the
        # model (only the model; records keep "unknown") sees the reference
        # point's value: as bad as counts for the hypervolume.
        data = {name: found[name] if found.get(name) is not None else objectives[name]["reference"]
                for name in objectives}
        if found.get("status") in GUARD_KILLS:
            # ended by an early-kill guard (see agent.py): as bad as counts, whatever
            # it reached before
            data = {name: objectives[name]["reference"] for name in objectives}
        client.complete_trial(index, data)
    return client, attached, (finished if pooled else finished_epochs) + (["pooled"] if pooled else [])


# ----------------------------------------------------------------- scheduler
class Optimizer:
    def __init__(self, config: dict, args: argparse.Namespace):
        self.config, self.args = config, args
        self.rng = random.Random(config["seed"] + int(time.time()))
        self.projects = {p.name: p for p in load_projects(config)}
        self.runs = load_history(config, self.projects)
        self.stopping = False
        self.client = None
        self.refit = True
        self.batch: Path | None = None
        self.health = ServerHealth(config)
        from concurrent.futures import ThreadPoolExecutor
        self.worker = ThreadPoolExecutor(1)
        self.ax_work = None    # the suggestion being computed
        self.ax_ready = None   # (project, params, chosen) waiting for a free slot
        # the server's layout, read in fill(): slots and the context each slot owns
        self.server_slots, self.slot_ctx = 0, None

    # ------------------------------------------------------------ state
    def running(self) -> list[Run]:
        return [run for run in self.runs if run.record.get("status") == "running" and run.alive()]

    def read_server(self) -> bool:
        """Slots and tokens per slot from /props. False when the server does not
        answer, or runs with -kvu (unsupported: slots would share one KV pool)."""
        upstream = self.config["server"]["upstream"]
        try:
            with urllib.request.urlopen(upstream + "/props", timeout=10) as reply:
                props = json.load(reply)
        except OSError:
            return False
        process = llama_rate.server_process(upstream)
        if process is not None and any(flag in process[1].split() for flag in ("-kvu", "--kv-unified")):
            raise SystemExit("llama-server runs with -kvu; the optimizer needs one fixed context per slot. "
                             "Restart it without -kvu.")
        if "total_slots" not in props:
            raise SystemExit(
                f"llama-server at {upstream} has no model loaded (role: {props.get('role', '?')}). "
                "Started without -m/-hf it runs as a model router, with no fixed slots to pin runs to. "
                "Restart it with the model given (-hf or -m).")
        self.server_slots = props["total_slots"]
        self.slot_ctx = props["default_generation_settings"]["n_ctx"]
        return True

    def current_local(self) -> list[Run]:
        return [run for run in self.runs if run.record.get("kind") == "local"
                and run.record.get("epoch") == self.config["epoch"]]

    # ------------------------------------------------------------ choices
    def pick_project(self) -> Project:
        mix = self.config["size_mix"]
        present = {p.size for p in self.projects.values()}
        classes = [name for name in mix if name in present]
        size = self.rng.choices(classes, [mix[name] for name in classes])[0]
        return self.rng.choice([p for p in self.projects.values() if p.size == size])

    def launches(self) -> int:
        return sum(1 for run in self.runs if run.record.get("epoch") == self.config["epoch"]
                   and not run.record.get("legacy"))

    def pareto(self) -> list[Run]:
        done = [run for run in self.runs if run.record.get("kind") == "local"
                and run.record.get("status") == "finished"
                and space.from_run(run.record.get("variant") or {}, run.record.get("local") or {})]
        scored = []
        for run in done:
            found = measurements(run, self.config)
            if found.get("resource_pct") is not None:
                scored.append((run, (found["accuracy_bits"], -found["resource_pct"], -found["cost_seconds"])))
        return [run for run, point in scored
                if not any(all(o >= p for o, p in zip(other, point)) and other != point
                           for _, other in scored)]

    def next_local(self, project: Project) -> tuple[dict, str]:
        """(parameters, how they were chosen)."""
        if len(self.current_local()) < self.config["initial_trials"]:
            return space.sample_initial(self.rng), "initial"
        every = self.config.get("replicate_every") or 0
        front = self.pareto()
        if every and front and self.launches() % every == every - 1:
            source = self.rng.choice(front)
            params = space.from_run(source.record.get("variant") or {}, source.record.get("local") or {})
            if params:
                return params, f"replicate of {source.folder.name}"
        return space.sample_initial(self.rng), "random while the model works"

    def suggest(self, project: Project) -> tuple[Project, dict, str]:
        """One Ax suggestion for this project (runs in the worker thread)."""
        if self.refit or self.client is None:
            self.refit = False
            self.client, attached, epochs = build_client(self.config, self.runs, self.projects)
            print(f"[optimizer] model rebuilt: {attached} runs, epochs {epochs}", flush=True)
        fixed = dict(project.features)
        epochs_param = EPOCH in self.client._experiment.search_space.parameters
        if epochs_param:
            fixed[EPOCH] = self.config["epoch"]
        trials = self.client.get_next_trials(max_trials=1, fixed_parameters=fixed)
        params = dict(next(iter(trials.values())))
        return project, {p.name: params[p.name] for p in space.PARAMETERS}, "ax"

    # ------------------------------------------------------------ launching
    @staticmethod
    def archived() -> tuple[str, ...]:
        import convert  # the harness sources a batch archives
        return (*convert.SOURCES, "custom_harness/experiments/space.py",
                "custom_harness/experiments/outcomes.py", "custom_harness/experiments/optimize.py",
                "custom_harness/experiments/optimize.yaml", "custom_harness/experiments/references.py")

    def ensure_batch(self) -> Path:
        if self.batch:
            return self.batch
        prefix = self.config.get("batch_prefix", "conversion_optimize")
        numbers = [int(path.name.rsplit("_", 1)[1]) for path in ROOT.glob(f"{prefix}_[0-9]*")]
        if numbers:
            # Resuming: keep adding to the latest batch while the harness it
            # archived is the one we would run now; a changed harness gets a new batch.
            latest = ROOT / f"{prefix}_{max(numbers):03d}"
            readme = (latest / "README.md").read_text() if (latest / "README.md").is_file() else ""
            if f"(epoch {self.config['epoch']})" in readme and all((latest / "harness_sources" / name).is_file()
                   and (latest / "harness_sources" / name).read_bytes() == (ROOT / name).read_bytes()
                   for name in self.archived()):
                self.batch = latest
                print(f"[optimizer] resuming batch {latest.name}", flush=True)
                return latest
        self.batch = ROOT / f"{prefix}_{max(numbers, default=-1) + 1:03d}"
        for sub in ("runs", "variants", "logs", "logs/.toolchain_slots"):
            (self.batch / sub).mkdir(parents=True, exist_ok=True)
        import convert  # the harness sources a batch archives
        archive = self.batch / "harness_sources"
        for name in self.archived():
            (archive / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, archive / name)
        (self.batch / "README.md").write_text(
            f"Optimizer batch started {datetime.now(timezone.utc).isoformat()} (epoch "
            f"{self.config['epoch']}). Runs execute harness_sources/convert.py. runs/*/optimizer.json "
            f"holds each run's parameters and measurements; pareto.md and status.md are rewritten "
            f"as runs finish.\n")
        return self.batch

    def capacity(self) -> int:
        """Runs this optimizer may have at once: every server slot not reserved by
        the baseline script (experiments/baselines.py)."""
        return max(0, self.server_slots - slot_claims.reserved())

    def launch(self, project: Project, params: dict, chosen: str) -> Run | None:
        """Launch one local-harness run on a free slot; None when no slot is free."""
        claimed = slot_claims.claim(self.server_slots)
        if claimed is None:
            return None
        # The run owns this llama-server slot until it ends: the proxy sends every
        # request with id_slot, and the run's process holds the slot's claim.
        slot, claim_fd = claimed
        batch = self.ensure_batch()
        index = len(list((batch / "runs").iterdir()))
        name = f"{index:04d}_{project.name}"
        folder = batch / "runs" / name
        folder.mkdir()
        seconds, out_tokens = kill_limits(project, self.config)
        options, local = space.run_settings(params, project.has_ip, self.slot_ctx)
        variant = {**options, "local": local}
        variant_file = batch / "variants" / f"{name}.yaml"
        variant_file.write_text(yaml.safe_dump(variant, sort_keys=False, width=100))
        proxy = f"http://127.0.0.1:{self.config['server']['proxy_port']}"
        endpoint = f"{proxy}/run/{folder.relative_to(ROOT)}/slot/{slot}/-"
        command = [self.config["python"], str(batch / "harness_sources" / "convert.py"),
                   "-m", "local",
                   "-i", str(project.path), "-o", str(folder), "--variant", str(variant_file),
                   "--endpoint", endpoint, "--time-limit", str(seconds),
                   "--token-budget", str(out_tokens), "--token-weights", "0", "1", "0"]
        record = {"epoch": self.config["epoch"], "kind": "local", "harness": "local",
                  "project": project.name, "project_size": project.size,
                  "project_features": project.features, "expected_loc": project.expected_loc,
                  "codex_reference": project.codex_reference, "chosen_by": chosen,
                  "parameters": params, "variant": options, "local": local,
                  "context_size": self.slot_ctx, "slot": slot, "server_slots": self.server_slots,
                  "kill_seconds": seconds,
                  "kill_output_tokens": out_tokens, "command": command,
                  "started_utc": datetime.now(timezone.utc).isoformat(), "status": "running"}
        # One machine-wide pool of toolchain slots, shared by every batch: runs
        # adopted from an earlier batch must not add their own 8 to it.
        slots = ROOT / ".toolchain_slots"
        slots.mkdir(exist_ok=True)
        environment = {**os.environ, "VRP_TOOLCHAIN_SLOTS": f"{slots}:{self.config['toolchain_jobs']}"}
        environment.pop("LD_LIBRARY_PATH", None)  # the optimizer venv's, not convert.py's
        console = (batch / "logs" / f"{name}.log").open("w")
        try:
            process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=console,
                                       stderr=subprocess.STDOUT, env=environment, start_new_session=True,
                                       pass_fds=(claim_fd,))
        finally:
            os.close(claim_fd)  # the run's process now holds the claim alone
            console.close()
        record["pid"] = process.pid
        run = Run(folder, record, process)
        write_record(run)
        self.runs.append(run)
        print(f"[optimizer] launched {name}: {chosen}, slot {slot}, "
              f"kill at {seconds / 3600:.1f} h / {out_tokens:.0f} output tokens", flush=True)
        return run

    def fill(self) -> None:
        if not self.read_server():  # one run per server slot, each pinned to its own (see launch)
            return  # server down: launch nothing
        slots = self.capacity()
        while not self.stopping and len(self.running()) < slots:
            if self.args.max_launches is not None and self.launches() >= self.args.max_launches:
                return
            if self.paused():
                return
            project = self.pick_project()
            # Ax suggestions take tens of seconds each, so they are computed one
            # at a time in the worker thread (which also keeps Ctrl-C immediate)
            # and launched as soon as each is ready; meanwhile free slots get
            # draws from the initial distribution, so occupancy never waits on the model.
            if self.ax_ready is None and self.ax_work is not None and self.ax_work.done():
                try:
                    self.ax_ready = self.ax_work.result()
                except Exception as error:  # a failed fit must not stop the batch
                    print(f"[optimizer] model suggestion failed: {type(error).__name__}: {error}", flush=True)
                self.ax_work = None
            if self.ax_ready is not None:
                if not self.try_launch(*self.ax_ready):
                    return  # keep the room that frees up for the model's suggestion
                self.ax_ready = None
                continue
            if self.ax_work is None and len(self.current_local()) >= self.config["initial_trials"]:
                ax_project = self.pick_project()
                self.ax_work = self.worker.submit(self.suggest, ax_project)
            if self.ax_work is not None and slots - len(self.running()) <= 2:
                return  # only a slot or two free: wait for the model rather than draw at random
            params, chosen = self.next_local(project)
            if not self.try_launch(project, params, chosen):
                return

    def try_launch(self, project: Project, params: dict, chosen: str) -> bool:
        """Launch on a free slot, unless this configuration's prompt alone would
        fill the slot's context (then the project is skipped for this draw)."""
        needed = context_needed(project, params, self.slot_ctx)
        if needed > self.slot_ctx:
            print(f"[optimizer] skipped {project.name}: with compact_at {params['compact_at']:.2f} its "
                  f"prompt needs a {needed}-token context, a server slot holds {self.slot_ctx}", flush=True)
            return True  # handled: do not hold the slot for it
        return self.launch(project, params, chosen) is not None

    def retire(self) -> None:
        """Stop running runs the current space no longer contains (a parameter
        removed or narrowed since they started). They would never be fitted, and
        they hold slots."""
        if not self.config.get("retire_out_of_space", True):
            return
        for run in self.running():
            if run.record.get("kind") != "local" or run.record.get("retired"):
                continue
            if space.from_run(run.record.get("variant") or {}, run.record.get("local") or {}) is None:
                run.record["retired"] = datetime.now(timezone.utc).isoformat()
                write_record(run)
                try:
                    os.killpg(run.record["pid"], signal.SIGTERM)
                except (OSError, KeyError):
                    pass
                print(f"[optimizer] retired {run.folder.name}: its configuration is outside "
                      f"today's space", flush=True)

    def paused(self) -> bool:
        """No launches while the server is stalled or the machine is short of RAM."""
        reason = self.health.pause_reason()
        if (reason is None) != (getattr(self, "_paused", None) is None):  # log changes of state only
            print(f"[optimizer] {'launches paused: ' + reason if reason else 'launches resumed'}",
                  flush=True)
        self._paused = reason
        return reason is not None

    def log_guard_kill(self, run: Run) -> None:
        """A run an early-kill guard ended (GUARD_KILLS): one line per kill in the
        batch's guard_kills.jsonl, with the agent's account (turn, detail, tokens
        reused vs expected for cache misses, the cache-relevant settings) and the run's
        parameters, so each kill traces back to the harness option that caused it."""
        event = {}
        for line in reversed((run.folder / "agent_events.jsonl").read_text(errors="replace").splitlines()):
            try:
                message = json.loads(line).get("message") or {}
            except ValueError:
                continue
            if message.get("type") == "done":
                event = message
                break
        entry = {"run": run.folder.name, "status": event.get("status"), "project": run.record.get("project"),
                 "slot": run.record.get("slot"),
                 "chosen_by": run.record.get("chosen_by"), "parameters": run.record.get("parameters"),
                 **{key: event.get(key) for key in ("turn", "compaction_request", "reused", "expected_at_least",
                                                    "prompt_total", "settings", "detail")}}
        with (run.folder.parent.parent / "guard_kills.jsonl").open("a") as stream:
            stream.write(json.dumps(entry, default=str) + "\n")
        print(f"[optimizer] GUARD KILL ({event.get('status')}) {run.folder.name}: {event.get('detail')}; "
              f"settings {event.get('settings')}", flush=True)

    def watch_server(self) -> None:
        self.health.sample(len(self.running()))

    def reap(self) -> None:
        for run in self.runs:
            if run.record.get("status") != "running" or run.alive():
                continue
            if run.process is not None:
                run.record["exit"] = run.process.returncode
            run.record["finished_utc"] = datetime.now(timezone.utc).isoformat()
            run.record.pop("outcome", None)
            retired = run.record.get("retired")
            run.record["status"] = "retired" if retired else "finished"
            found = measurements(run, self.config)
            stalled = self.health.stalled_during(run.record.get("started_utc"))
            run.record["server_stalled_seconds"] = stalled
            elapsed = found.get("elapsed_seconds") or 0
            if found.get("status") is None:
                # The harness never recorded an end: the run was killed from
                # outside (machine restart, server crash). That says nothing
                # about its configuration, so the model never sees it.
                run.record["status"] = "lost"
            elif run.record.get("status") == "retired" or (elapsed and stalled > 0.25 * elapsed):
                # Retired by the optimizer, or the server barely worked for a
                # quarter of its life (out of RAM, crashed, restarted): not its config's doing.
                run.record["status"] = "lost"
            elif found.get("status") in INFRASTRUCTURE_ENDINGS:
                run.record["status"] = "lost"
                run.record["lost_because"] = found.get("status")
            elif infrastructure_failure(run.folder):
                run.record["status"] = "lost"
                run.record["lost_because"] = f"evaluator: {infrastructure_failure(run.folder)}"
            write_record(run)
            if found.get("status") in GUARD_KILLS + INFRASTRUCTURE_ENDINGS:
                self.log_guard_kill(run)
            self.refit = True
            print(f"[optimizer] finished {run.folder.name}: accuracy {found['accuracy_bits']:.1f} "
                  f"bits, resources {found.get('resource_pct', float('nan')):.2f}%, cost "
                  f"{found['cost_seconds']:.0f} s ({found.get('status')})", flush=True)
            self.report()

    # ------------------------------------------------------------ reports
    def report(self) -> None:
        prefix = self.config.get("batch_prefix", "conversion_optimize")
        batch = self.batch or max(ROOT.glob(f"{prefix}_[0-9]*"), default=None)
        if batch is None:
            return
        lines = [f"# Optimizer report ({datetime.now(timezone.utc).isoformat(timespec='minutes')})", "",
                 "Observed Pareto front of local-harness runs (no other run is at least as good on "
                 "all three measurements and better on one). Accuracy: bits (exact = output bits + "
                 f"{outcomes.EXACT_BONUS}); resources: LUT+FF+BRAM+DSP % of the device; cost: "
                 "ensemble server-seconds (outcomes.py).", "",
                 "| run | epoch | project | accuracy bits | resources % | cost s | generated tok | "
                 "status | non-legacy parameters |", "|---|---|---|---|---|---|---|---|---|"]
        for run in sorted(self.pareto(), key=lambda r: -r.record["outcome"]["accuracy_bits"]):
            found = run.record["outcome"]
            params = space.from_run(run.record.get("variant") or {}, run.record.get("local") or {}) or {}
            changed = ", ".join(f"{k}={v}" for k, v in params.items()
                                if v != space.BY_NAME[k].legacy)
            lines.append(f"| {run.folder.parent.parent.name}/{run.folder.name} | {run.record['epoch']} | "
                         f"{run.record['project']} | {found['accuracy_bits']:.1f} | "
                         f"{found['resource_pct']:.2f} | {found['cost_seconds']:.0f} | "
                         f"{found['generated_tokens']} | {found.get('status')} | {changed} |")
        running = self.running()
        lines += ["", f"## Running: {len(running)} runs on {self.server_slots or '?'} server slots "
                      f"({slot_claims.reserved()} reserved by experiments/baselines.sh)", ""]
        for run in running:
            lines.append(f"- {run.folder.name}: slot {run.record.get('slot')}, {run.record.get('chosen_by')}")
        (batch / "pareto.md").write_text("\n".join(lines) + "\n")

    # ------------------------------------------------------------ main loop
    def run(self) -> None:
        proxy_ready(self.config, len(self.running()))
        for run in self.running():
            print(f"[optimizer] adopted running {run.folder}", flush=True)
        # Ctrl-C, kill, or closing the terminal: everything comes down now.
        # SIGUSR1 (kill -USR1) only stops launching and lets runs finish.
        signal.signal(signal.SIGINT, self.shutdown)
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGHUP, self.shutdown)
        signal.signal(signal.SIGUSR1, self.stop)
        while True:
            self.reap()
            if self.stopping and not self.running():
                break
            self.watch_server()
            if not self.stopping:
                self.retire()
                self.fill()
            if self.args.max_launches is not None and self.launches() >= self.args.max_launches \
                    and not self.running():
                break
            time.sleep(10)
        self.report()

    def shutdown(self, *_):
        """Ctrl-C, SIGTERM or SIGHUP: stop everything now, every run with its
        agent, Vivado and xsim processes. The killed runs are marked lost now
        and never fitted."""
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        running = self.running()
        print(f"[optimizer] shutting down: stopping {len(running)} runs", flush=True)
        now = datetime.now(timezone.utc).isoformat()
        for run in running:  # killed from outside: says nothing about the configuration
            run.record.update(status="lost", lost_because="optimizer shutdown", finished_utc=now)
            try:
                write_record(run)
            except OSError:
                pass
        trees = [process_tree(run.record["pid"]) for run in running if run.record.get("pid")]
        pids = [pid for tree in trees for pid in tree]
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in pids:
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            deadline = time.monotonic() + 3
            while sig == signal.SIGTERM and time.monotonic() < deadline and any(alive(pid) for pid in pids):
                time.sleep(0.2)
        print("[optimizer] stopped", flush=True)
        os._exit(0)  # without waiting for a model fit running in its worker thread

    def stop(self, *_):
        """SIGUSR1: no more launches; running runs finish (a second one exits
        and leaves them running; they are adopted on the next start)."""
        if self.stopping:
            print("[optimizer] exiting now; runs keep going and are adopted on restart", flush=True)
            self.report()
            raise SystemExit(0)
        self.stopping = True
        print("[optimizer] no more launches; waiting for running runs (kill -USR1 again to leave "
              "them running and exit)", flush=True)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # a zombie is dead for our purposes
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def process_tree(root: int) -> list[int]:
    """root and all its descendants (from /proc), children first."""
    children: dict[int, list[int]] = {}
    for stat in glob.glob("/proc/[0-9]*/stat"):
        try:
            fields = open(stat).read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        children.setdefault(int(fields[1]), []).append(int(stat.split("/")[2]))
    order, stack = [], [root]
    while stack:
        pid = stack.pop()
        order.append(pid)
        stack.extend(children.get(pid, []))
    return order[::-1]


# Room a run needs beyond its prompt before compaction: a first response, a tool result.
FIRST_TURN_ROOM = 4096


def context_needed(project: Project, params: dict, slot_ctx: int) -> int:
    """Smallest cap at which this configuration's prompt leaves FIRST_TURN_ROOM
    below the compaction point. The prompt is rendered exactly as convert.py
    will render it and counted the way the harness does (3 characters/token,
    system prompt and tool definitions included)."""
    import convert
    import variants
    from custom_harness import agent
    options, local = space.run_settings(params, project.has_ip, slot_ctx)
    prompt = convert.make_prompt(project.path, ROOT / "conversion_x", "", None,
                                 {**variants.DEFAULTS, **options})
    overhead = len(json.dumps([agent.BASH, *agent.FILE_TOOLS, *agent.EVAL, agent.VIVADO_TCL])) \
        + len(agent.SYSTEM_EVAL) + 1000
    tokens = (len(prompt) + overhead) // agent.CHARS_PER_TOKEN
    return int(math.ceil((tokens + FIRST_TURN_ROOM) / local["compact_at"]))


class ServerHealth:
    """Watches llama-server /metrics. A stall is a stretch where runs are
    waiting on it but it processes almost nothing (out of RAM, crashed,
    restarting): launches pause, and runs that spent much of their life in one
    are not fitted (their result says nothing about their configuration)."""

    def __init__(self, config: dict):
        health = config.get("health") or {}
        self.url = config["server"]["upstream"]
        self.window = 60.0 * health.get("stall_minutes", 15)
        self.min_rate = health.get("min_tokens_per_minute", 500)
        self.min_ram = health.get("min_free_ram_gb", 6)
        self.samples: list[tuple[float, float]] = []   # (time, prompt + generated tokens)
        self.stalls: list[list[float]] = []             # [start, end]
        self.last = 0.0
        self.log = None

    def tokens(self) -> float | None:
        try:
            with urllib.request.urlopen(f"{self.url}/metrics", timeout=10) as reply:
                text = reply.read().decode()
        except OSError:
            return None
        total = 0.0
        for line in text.splitlines():
            if line.startswith(("llamacpp:prompt_tokens_total ", "llamacpp:tokens_predicted_total ")):
                total += float(line.split()[1])
        return total

    def sample(self, running: int) -> None:
        now = time.time()
        if now - self.last < 60:
            return
        self.last = now
        tokens = self.tokens()
        if tokens is None:  # unreachable: count as no progress
            tokens = self.samples[-1][1] if self.samples else 0.0
        elif self.samples and tokens < self.samples[-1][1]:  # server restarted: counters reset
            self.samples = []
        self.samples.append((now, tokens))
        self.samples = [s for s in self.samples if now - s[0] <= self.window]
        span = self.samples[-1][0] - self.samples[0][0]
        rate = (self.samples[-1][1] - self.samples[0][1]) / (span / 60) if span > 0 else None
        stalled = running > 0 and span >= 0.9 * self.window and rate is not None and rate < self.min_rate
        if stalled and not (self.stalls and self.stalls[-1][1] is None):
            self.stalls.append([now - span, None])
            print(f"[optimizer] server stalled: {rate:.0f} tokens/min over {span / 60:.0f} min with "
                  f"{running} runs waiting", flush=True)
        elif not stalled and self.stalls and self.stalls[-1][1] is None:
            self.stalls[-1][1] = now
            print("[optimizer] server working again", flush=True)

    def pause_reason(self) -> str | None:
        if self.stalls and self.stalls[-1][1] is None:
            return "the server is stalled"
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemAvailable:"):
                    free = int(line.split()[1]) / 1024 ** 2
                    if free < self.min_ram:
                        return f"only {free:.1f} GB RAM available (< {self.min_ram})"
        except OSError:
            pass
        return None

    def stalled_during(self, started_utc: str | None) -> float:
        if not started_utc:
            return 0.0
        start = datetime.fromisoformat(started_utc).timestamp()
        now = time.time()
        return sum(max(0.0, min(end or now, now) - max(begin, start)) for begin, end in self.stalls)


def proxy_ready(config: dict, running: int = 0) -> None:
    """Start custom_harness/proxy.py (detached) unless it already answers."""
    port, upstream = config["server"]["proxy_port"], config["server"]["upstream"]
    url = f"http://127.0.0.1:{port}/proxy/health"
    try:
        health = json.loads(urllib.request.urlopen(url, timeout=5).read())
        if health.get("slot_state") and health.get("prefix_cache"):
            return
        # An older proxy without /proxy/slot/N (which the request guard needs) or
        # prompt-prefix checkpoints (prefix_cache.py). Replacing it drops in-flight
        # requests, so only when nothing is running.
        if running:
            print("[optimizer] the proxy predates /proxy/slot/N or prefix checkpoints; restart it once "
                  "no runs are going", flush=True)
            return
        for pid in subprocess.run(["pgrep", "-f", "custom_harness/proxy.py"], text=True,
                                  capture_output=True).stdout.split():
            os.kill(int(pid), signal.SIGTERM)
        time.sleep(1)
    except (OSError, ValueError):
        pass
    log = (ROOT / "custom_harness" / "experiments" / "proxy.log").open("a")
    subprocess.Popen([config["python"], str(ROOT / "custom_harness" / "proxy.py"), "--port", str(port),
                      "--upstream", upstream], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     start_new_session=True, env={k: v for k, v in os.environ.items()
                                                  if k != "LD_LIBRARY_PATH"})
    for _ in range(50):
        time.sleep(0.2)
        try:
            urllib.request.urlopen(url, timeout=5).read()
            return
        except OSError:
            pass
    raise SystemExit(f"proxy did not start on port {port}; see custom_harness/experiments/proxy.log")


def dry_run(optimizer: Optimizer) -> None:
    config = optimizer.config
    by_size: dict[str, list[Project]] = {}
    for project in optimizer.projects.values():
        by_size.setdefault(project.size, []).append(project)
    for size, members in by_size.items():
        refs = sum(p.codex_reference for p in members)
        print(f"{size}: {len(members)} projects ({refs} with a Codex reference)")
        for project in sorted(members, key=lambda p: p.expected_loc)[:: max(1, len(members) // 4)]:
            seconds, tokens = kill_limits(project, config)
            print(f"  e.g. {project.name}: ~{project.expected_loc:.0f} LOC, difficulty "
                  f"{project.features['project_difficulty']}, kill at {seconds / 3600:.1f} h or "
                  f"{tokens:.0f} output tokens")
    print(f"history: {len(optimizer.runs)} runs mapped from {config['history']}")
    usable = [run for run in optimizer.runs
              if space.from_run(run.record.get("variant") or {}, run.record.get("local") or {})]
    print(f"  {len(usable)} map into today's space; the rest used removed values "
          f"({', '.join(space.REMOVED)})")
    params = space.sample_initial(optimizer.rng)
    project = optimizer.pick_project()
    if optimizer.read_server():
        context = optimizer.slot_ctx
        print(f"server: {optimizer.server_slots} slots of {context} tokens (one run per slot)")
    else:
        from custom_harness.run import load_settings
        context = load_settings()["context_size"]
        print(f"server not answering; showing settings.yaml's context_size {context}")
    options, local = space.run_settings(params, project.has_ip, context)
    print(f"\nan initial draw for {project.name}:\n" + yaml.safe_dump({**options, "local": local},
                                                                      sort_keys=False, width=100))
    finished = [run for run in optimizer.current_local() if not run.alive()
                and run.record.get("status") == "finished"]
    if len(optimizer.current_local()) < config["initial_trials"]:
        print(f"epoch {config['epoch']}: {len(optimizer.current_local())} of {config['initial_trials']} "
              f"initial draws launched ({len(finished)} finished); Ax takes over after that, so it "
              "is not fitted here")
        return
    started = time.time()
    client, attached, epochs = build_client(config, optimizer.runs, optimizer.projects)
    fixed = dict(project.features)
    if EPOCH in client._experiment.search_space.parameters:
        fixed[EPOCH] = config["epoch"]
    trial = next(iter(client.get_next_trials(max_trials=1, fixed_parameters=fixed).values()))
    print(f"Ax: fitted {attached} runs over epochs {epochs} and suggested a run in "
          f"{time.time() - started:.0f} s; its compact_at {trial['compact_at']:.2f}, reasoning "
          f"{trial['reasoning']}, tools {trial['tools']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--dry-run", action="store_true", help="check everything; launch nothing")
    parser.add_argument("--report", action="store_true", help="rewrite pareto.md and exit")
    parser.add_argument("--max-launches", type=int, help="stop launching after this many (this epoch)")
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text())
    optimizer = Optimizer(config, args)
    if args.dry_run:
        return dry_run(optimizer)
    if args.report:
        return optimizer.report()
    optimizer.run()


if __name__ == "__main__":
    main()
