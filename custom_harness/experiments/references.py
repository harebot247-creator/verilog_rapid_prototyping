"""Codex reference results per project: how big and how hard each conversion is.

Codex (gpt-6-luna) has converted every vivado_match project and the small
suite. Its final RTL size and output tokens give each project an expected size
(for kill limits and size classes) and a difficulty (an optimizer context
feature). Projects Codex never finished get an estimate: from the suite's
declared size when optimize.yaml gives one, else from the median.

    python -m custom_harness.experiments.references   # print the table
"""
from __future__ import annotations

import glob
import json
import math
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RTL_SUFFIXES = (".sv", ".v", ".svh", ".vh")


def rtl_loc(conversion: Path) -> int:
    """Non-blank lines of hand-written RTL (generated IP netlists excluded)."""
    total = 0
    for path in (conversion / "rtl").rglob("*"):
        if not path.is_file() or path.suffix not in RTL_SUFFIXES:
            continue
        text = path.read_text(errors="ignore")
        if "begin_keywords" in text[:200] or "NotValidForBitStream" in text:
            continue
        total += sum(1 for line in text.splitlines() if line.strip())
    return total


def codex_runs(batches: list[str]) -> list[dict]:
    runs = []
    for pattern in batches:
        for batch in sorted(glob.glob(str(ROOT / pattern))):
            info = (Path(batch) / "model_info.yaml")
            if not info.is_file() or '"codex"' not in info.read_text():
                continue
            for folder in sorted(Path(batch).glob("conversion_*")):
                try:
                    session = json.loads((folder / "session.json").read_text())
                    run = json.loads((folder / "run.json").read_text())
                except (OSError, ValueError):
                    continue
                runs.append({"project": Path(session["input"]).name, "input": session["input"],
                             "status": run.get("status"), "output_tokens": run.get("output_tokens") or 0,
                             "minutes": (run.get("elapsed_seconds") or 0) / 60,
                             "loc": rtl_loc(folder), "folder": str(folder.relative_to(ROOT))})
    return runs


def table(batches: list[str]) -> dict[str, dict]:
    """project name -> {loc, output_tokens, minutes, runs}; completed runs only."""
    by_project: dict[str, list[dict]] = {}
    for run in codex_runs(batches):
        if run["status"] == "completed" and run["loc"] > 0 and run["output_tokens"] > 0:
            by_project.setdefault(run["project"], []).append(run)
    return {name: {"loc": statistics.median(r["loc"] for r in runs),
                   "output_tokens": statistics.median(r["output_tokens"] for r in runs),
                   "minutes": statistics.median(r["minutes"] for r in runs),
                   "runs": [r["folder"] for r in runs]}
            for name, runs in by_project.items()}


def tokens_for_loc(refs: dict[str, dict]):
    """log10(output tokens) as a straight-line function of log10(LOC), fitted to Codex."""
    points = [(math.log10(r["loc"]), math.log10(r["output_tokens"])) for r in refs.values()]
    if len(points) < 2:
        return lambda loc: 5000.0
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    slope = (sum((x - mean_x) * (y - mean_y) for x, y in points)
             / max(1e-9, sum((x - mean_x) ** 2 for x, _ in points)))
    return lambda loc: 10 ** (mean_y + slope * (math.log10(max(loc, 1)) - mean_x))


if __name__ == "__main__":
    import yaml
    config = yaml.safe_load((Path(__file__).parent / "optimize.yaml").read_text())
    refs = table(config["codex_reference_batches"])
    for name, ref in sorted(refs.items(), key=lambda item: item[1]["loc"]):
        print(f"{name:32s} loc {ref['loc']:6.0f}  codex output {ref['output_tokens']:7.0f} tok  "
              f"{ref['minutes']:5.1f} min")
    print(f"{len(refs)} projects with a completed Codex reference")
