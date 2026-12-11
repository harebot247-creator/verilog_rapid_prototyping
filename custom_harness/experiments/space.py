"""THE PARAMETER SPACE: every knob the optimizer (optimize.py) may turn.

Review and edit this file; nothing else enumerates parameters. Each Param says
where it acts:

  prompt            a variants.py option: changes the prompt or sandbox of every
                    harness (custom, Codex, Claude Code, Qwen Code)
  sentence          one optional sentence in the conversion prompt (every harness);
                    on = the sentence is included
  local             a custom_harness/settings.yaml key (custom harness only)
  compact_sentence  one optional sentence appended to the compaction-notes request
  resume_sentence   one optional sentence in the message that resumes after compaction

Removing a parameter: move it to REMOVED with the value it is now frozen at.
Runs that used a different value no longer describe something the harness can
run, so the optimizer stops fitting them; runs that used that value stay.
Adding a parameter: give it a ``legacy`` value, the setting that reproduces the
harness before it existed; every older run is placed there. Changing what an
existing parameter does: bump EPOCH in optimize.yaml instead (see optimize.py).

``init`` is the initial distribution, sampled until the optimizer has enough
data in the current epoch: a fixed value, a {value: weight} dict, a probability
(bool), or ("loguniform"/"lognormal"/"uniform", ...) for ranges.

The context size is not a parameter: every run gets its llama-server slot's
whole context (the server runs without -kvu, so each slot owns a fixed n_ctx;
optimize.py reads it from /props and passes it to run_settings).

Group sizes (asserted at the bottom): compaction and context management are
~30% of the parameters, counting the compaction prompt sentences.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Param:
    name: str
    group: str        # reasoning | context | compaction | prompt | tools | visibility
    target: str       # prompt | sentence | local | compact_sentence | resume_sentence
    kind: str         # choice | bool | int | float
    values: tuple = ()
    bounds: tuple = ()
    log: bool = False
    ordered: bool = False
    legacy: object = None
    init: object = None
    text: str = ""
    doc: str = ""


def choice(name, group, target, values, legacy, init=None, ordered=False, doc=""):
    return Param(name, group, target, "choice", tuple(values), legacy=legacy,
                 init=init if init is not None else {v: 1 for v in values}, ordered=ordered, doc=doc)


def flag(name, group, target, legacy, init=0.5, text="", doc=""):
    return Param(name, group, target, "bool", (False, True), legacy=legacy, init=init, text=text, doc=doc)


def integer(name, group, target, bounds, legacy, init, log=False, doc=""):
    return Param(name, group, target, "int", bounds=bounds, log=log, legacy=legacy, init=init, doc=doc)


def real(name, group, target, bounds, legacy, init, doc=""):
    return Param(name, group, target, "float", bounds=bounds, legacy=legacy, init=init, doc=doc)


S = "sentence"
PARAMETERS: list[Param] = [
    # ---------------------------------------------------------------- reasoning
    choice("reasoning", "reasoning", "local", ("none", "low", "medium"), legacy="medium",
           init={"none": 1, "low": 1, "medium": 1}, ordered=True,
           doc="Qwen chat-template thinking: none (enable_thinking off) or the reasoning_effort. "
               "xhigh is not tested (overnight it cost 4-7x medium on accum); runs that used "
               "it or high are not fitted. Legacy medium is the server's template default."),
    flag("preserve_thinking", "reasoning", "local", legacy=True, init=0.7,
         doc="Resend earlier reasoning (keeps the KV prefix cached) or drop it."),
    integer("max_tokens_per_turn", "reasoning", "local", (1024, 65536), legacy=65536,
            init=("loguniform", 2048, 65536), log=True,
            doc="Output cap per response; >= the slot's context means none. A cut-off "
                "response is told so and continues."),
    integer("continue_nudges", "reasoning", "local", (0, 2), legacy=0, init={0: 3, 1: 1, 2: 1},
            doc="Times the harness answers a finishing message with 'measure once more and "
                "improve' before accepting it: how hard to push past the first finish."),

    # ------------------------------------------------------- context / compaction
    real("compact_at", "compaction", "local", (0.4, 0.92), legacy=0.75, init=("uniform", 0.5, 0.9),
         doc="Compact when prompt + output reaches this fraction of the slot's context."),
    choice("compaction_mode", "compaction", "local", ("notes", "elide_first"), legacy="notes",
           doc="elide_first: first shorten old tool outputs (no model call); write notes "
               "only if that frees too little."),
    choice("compaction_notes", "compaction", "local", ("free", "template", "minimal"),
           legacy="free", doc="Shape of the notes request: one paragraph, fixed headings, "
                              "or at most ten lines."),
    flag("notes_thinking", "compaction", "local", legacy=True, init=0.5,
         doc="Let the model reason while writing notes (else thinking off for that call)."),
    integer("notes_max_tokens", "compaction", "local", (256, 8192), legacy=8192,
            init=("loguniform", 512, 8192), log=True, doc="Output cap of the notes call."),
    integer("keep_recent", "compaction", "local", (0, 4), legacy=0, init={0: 2, 1: 2, 2: 1, 4: 1},
            doc="Most recent exchanges (assistant turn + tool results) kept verbatim "
                "after the notes."),
    integer("reasoning_tail", "compaction", "local", (0, 6000), legacy=3000,
            init=("uniform", 0, 6000),
            doc="Characters of the newest reasoning kept when old reasoning is dropped "
                "to make room for notes."),
    choice("context_notice", "compaction", "local", ("none", "tool_results", "with_system"),
           legacy="none", init={"none": 1, "tool_results": 1, "with_system": 1},
           doc="'[context: X/CAP tok, Y before compaction]' after each turn's tool results; "
               "with_system also states the cap and the compaction point in the system prompt."),
    real("tool_output_share", "compaction", "local", (0.05, 0.4), legacy=0.2,
         init=("uniform", 0.08, 0.35), doc="Largest fraction of the cap one tool result may take."),
    flag("c_measurements", "compaction", "compact_sentence", legacy=False,
         text="List every measurement with its exact numbers and the design change it measured."),
    flag("c_file_state", "compaction", "compact_sentence", legacy=False,
         text="For each file you wrote, say whether it is current, broken or superseded."),
    flag("c_next_call", "compaction", "compact_sentence", legacy=False,
         text="End with the exact next tool call you will make."),
    flag("c_failed_ideas", "compaction", "compact_sentence", legacy=False,
         text="List the approaches that failed and why, so they are not retried."),
    flag("r_reread", "compaction", "resume_sentence", legacy=False,
         text="Read your RTL files before changing them: the notes may not match them exactly."),
    flag("r_measure_first", "compaction", "resume_sentence", legacy=False,
         text="Start by running sim to confirm where the design stands."),

    # ------------------------------------------------------------------- tools
    choice("tools", "tools", "local", ("bash", "eval"), legacy="bash", init={"bash": 1, "eval": 2},
           doc="bash + file tools, or sim/synth/read/write tools only (no shell)."),
    choice("tool_output", "tools", "local", ("full", "short"), legacy="full",
           doc="short: sim/synth reports reduced to measurement and error lines."),
    flag("eval_vivado", "tools", "local", legacy=False, init=0.3,
         doc="Eval tool set also gets a vivado_tcl tool (persistent vtcl session). "
             "Forced on when ip_blocks allows IP."),

    # ------------------------------------------------------- prompt (all harnesses)
    choice("planning", "prompt", "prompt", ("full", "short", "none"), legacy="full",
           init={"full": 1, "short": 2, "none": 2}),
    choice("targets", "prompt", "prompt", ("none", "design_point", "full_ip"), legacy="none",
           init={"none": 1, "design_point": 2, "full_ip": 2},
           doc="Show the Xilinx IP's measurements (vivado_match projects only; others: none)."),
    choice("reference", "prompt", "prompt", ("read", "inline"), legacy="read"),
    choice("objective", "prompt", "prompt", ("current", "match_ip"), legacy="current"),
    choice("stop", "prompt", "prompt", ("implemented", "open", "two_more"), legacy="open",
           ordered=True, doc="How hard the prompt pushes past a working design."),
    choice("start_rtl", "prompt", "prompt", ("blank", "skeleton"), legacy="blank", init={"blank": 2, "skeleton": 1}),
    choice("example", "prompt", "prompt", ("none", "one"), legacy="none"),
    choice("eval_defaults", "prompt", "prompt", ("current", "quick"), legacy="current"),
    choice("visibility", "visibility", "prompt", ("full", "minimal"), legacy="full",
           doc="minimal hides evaluator sources, the original project and run records."),
    choice("ip_blocks", "prompt", "prompt", ("unmentioned", "forbid", "allow", "encourage"),
           legacy="unmentioned", init={"unmentioned": 2, "forbid": 1, "allow": 2, "encourage": 2},
           doc="Vivado IP cores as building blocks (generated in vtcl, netlist into rtl/)."),
    choice("ip_catalog", "prompt", "prompt", ("none", "names", "examples"), legacy="none",
           doc="With ip_blocks allow/encourage: list the IP cores known to work here (never "
               "the core the project reproduces), optionally with an example CONFIG from "
               "another project."),
    flag("timing_paragraph", "prompt", "prompt", legacy=True, init=0.6,
         doc="Keep the prompt's Timing paragraph."),
    flag("act_early", "prompt", S, legacy=False,
         text="Write a first complete version of the RTL within your first few responses and "
              "measure it; improve from measurements rather than from long deliberation."),
    flag("brief_reasoning", "prompt", S, legacy=False,
         text="Keep your reasoning brief. When a measurement would answer a question, run it "
              "instead of reasoning about what it would show."),
    flag("single_file", "prompt", S, legacy=False,
         text="Put the whole design in one file, rtl/top.sv, unless it grows past a few "
              "hundred lines."),
    flag("no_exploration", "prompt", S, legacy=False,
         text="Look only inside this conversion folder: TOOL_GUIDE.md, python/ and "
              "evaluator/ (the evaluator sources) hold everything you need."),
    flag("widths_first", "prompt", S, legacy=False,
         text="Before writing RTL, derive the bit width of every intermediate value from the "
              "Python, including the growth of every sum and product."),
    flag("mirror_python", "prompt", S, legacy=False,
         text="Mirror the structure of python/main.py in the RTL: one block per Python stage, in "
              "the same order and with the same names."),
    flag("python_probe", "prompt", S, legacy=False,
         text="When sim reports mismatches, compare the RTL against intermediate values from "
              "python/main.py for the first failing samples."),
    flag("small_edits", "prompt", S, legacy=False,
         text="Change one thing at a time and rerun sim after every edit."),
    flag("read_errors", "prompt", S, legacy=False,
         text="After a failing sim, read IO/errors.json: it lists the worst mismatches with "
              "their inputs."),
    flag("exact_first", "prompt", S, legacy=False,
         text="Reach bit-exact output (or the best precision you can) before any resource or "
              "timing work."),
    flag("use_hard_blocks", "prompt", S, legacy=False,
         text="Map multiplications onto DSP48E1 slices and storage of more than a few dozen "
              "words onto block RAM."),
    flag("pipeline_default", "prompt", S, legacy=False,
         text="Register every arithmetic stage from the start: a few cycles of latency are "
              "cheap compared with redesigning for timing later."),
    flag("backpressure_early", "prompt", S, legacy=False,
         text="Test backpressure early with sim --drain-stall 20; handshake bugs are cheaper "
              "to fix before the datapath grows."),
    flag("short_report", "prompt", S, legacy=False,
         text="When you finish, report the measurements in a few lines."),
    flag("trust_tools", "prompt", S, legacy=False,
         text="The evaluator commands work; a slow one is queued for a toolchain slot, so wait "
              "for it instead of investigating."),
]

# name -> frozen value. Runs that used another value are no longer fitted.
REMOVED: dict[str, object] = {
    "temperature": None,       # server default (user decision 2026-11-09)
    "budget_notice": False,    # old-format notice, superseded by context_notice
}

BY_NAME = {p.name: p for p in PARAMETERS}
assert len(BY_NAME) == len(PARAMETERS), "duplicate parameter names"
_compaction = sum(p.group in ("compaction", "context") for p in PARAMETERS)
assert 0.25 <= _compaction / len(PARAMETERS) <= 0.35, (_compaction, len(PARAMETERS))


def check(param: Param, value) -> None:
    """Raise if value is outside the parameter's domain."""
    if param.kind in ("choice", "bool"):
        if value not in param.values:
            raise ValueError(f"{param.name}={value!r} not in {param.values}")
    elif not (param.bounds[0] <= value <= param.bounds[1]):
        raise ValueError(f"{param.name}={value!r} outside {param.bounds}")


for _p in PARAMETERS:
    check(_p, _p.legacy)


def draw(p: Param, rng: random.Random):
    """One value of one parameter from its ``init`` distribution."""
    return sample_initial(rng, [p])[p.name]


def sample_initial(rng: random.Random, parameters: list[Param] | None = None) -> dict:
    """One draw from the initial distribution."""
    drawn = {}
    for p in parameters or PARAMETERS:
        spec = p.init
        if p.kind == "bool":
            value = rng.random() < (spec if isinstance(spec, (int, float)) else 0.5)
        elif isinstance(spec, dict):
            options, weights = zip(*spec.items())
            value = rng.choices(options, weights)[0]
        elif isinstance(spec, tuple):
            low, high = p.bounds
            if spec[0] == "uniform":
                value = rng.uniform(spec[1], spec[2])
            elif spec[0] == "loguniform":
                value = math.exp(rng.uniform(math.log(spec[1]), math.log(spec[2])))
            elif spec[0] == "lognormal":
                value = math.exp(rng.gauss(math.log(spec[1]), spec[2]))
            else:
                raise ValueError(f"{p.name}: unknown init {spec!r}")
            value = min(max(value, low), high)
        else:
            value = spec
        if p.kind == "int":
            value = int(round(value))
        drawn[p.name] = value
    return drawn


def run_settings(params: dict, project_has_ip: bool, context_size: int) -> tuple[dict, dict]:
    """Optimizer parameters -> (variant options, local settings overrides), the
    two halves of a convert.py --variant file. context_size is the server slot's
    n_ctx, the conversation's hard cap (not a parameter)."""
    options, local = {}, {"context_size": int(context_size)}
    sentences, compact_extra, resume_extra = [], [], []
    for p in PARAMETERS:
        value = params[p.name]
        if p.target == "prompt":
            options[p.name] = value
        elif p.target == "sentence":
            if value:
                sentences.append(p.text)
        elif p.target == "compact_sentence":
            if value:
                compact_extra.append(p.text)
        elif p.target == "resume_sentence":
            if value:
                resume_extra.append(p.text)
        elif p.name == "reasoning":
            local["thinking"] = value != "none"
            local["reasoning_effort"] = "medium" if value == "none" else value
        else:
            local[p.name] = value
    if not project_has_ip:  # IP reference rows exist only for vivado_match
        options["targets"] = "none"
        if options["objective"] == "match_ip":
            options["objective"] = "current"
    options["sentences"] = sentences
    local["compact_extra"] = compact_extra
    local["resume_extra"] = resume_extra
    if local["max_tokens_per_turn"] >= local["context_size"]:
        local["max_tokens_per_turn"] = None
    if local["notes_max_tokens"] >= BY_NAME["notes_max_tokens"].bounds[1]:
        local["notes_max_tokens"] = None  # the top of the range means no cap
    if options["ip_blocks"] in ("allow", "encourage"):
        local["eval_vivado"] = True
    return options, local


def from_run(options: dict, local: dict) -> dict | None:
    """A finished run's recorded variant options and local settings -> parameters
    in today's space, or None when the run used a value that no longer exists.
    Settings a run predates take their legacy value."""
    params = {}
    sentence_texts = set(options.get("sentences") or [])
    compact_texts = set(local.get("compact_extra") or [])
    resume_texts = set(local.get("resume_extra") or [])
    for name, frozen in REMOVED.items():
        recorded = local.get(name, options.get(name, frozen))
        if recorded != frozen:
            return None
    for p in PARAMETERS:
        if p.target == "prompt":
            value = options.get(p.name, p.legacy)
        elif p.target == "sentence":
            value = p.text in sentence_texts
        elif p.target == "compact_sentence":
            value = p.text in compact_texts
        elif p.target == "resume_sentence":
            value = p.text in resume_texts
        elif p.name == "reasoning":
            value = local.get("reasoning_effort", p.legacy) if local.get("thinking", True) else "none"
        else:
            value = local.get(p.name, p.legacy)
            if value is None and p.name in ("max_tokens_per_turn", "notes_max_tokens"):
                value = p.bounds[1]
        if p.kind == "int":
            value = int(value)
        elif p.kind == "float":
            value = float(value)
        try:  # a value outside today's range is a configuration that no longer exists
            check(p, value)
        except ValueError:
            return None
        params[p.name] = value
    return params


def summary() -> str:
    """A readable table of the space (python -m custom_harness.experiments.space)."""
    lines = []
    for group in dict.fromkeys(p.group for p in PARAMETERS):
        lines.append(f"\n## {group}")
        for p in PARAMETERS:
            if p.group != group:
                continue
            domain = (" | ".join(map(str, p.values)) if p.kind in ("choice", "bool")
                      else f"{p.bounds[0]}..{p.bounds[1]}{' log' if p.log else ''}")
            lines.append(f"- {p.name} [{p.target}] {domain}; legacy {p.legacy!r}; init {p.init!r}")
            if p.text:
                lines.append(f"    \"{p.text}\"")
            if p.doc:
                lines.append(f"    {p.doc}")
    lines.append(f"\n{len(PARAMETERS)} parameters, {_compaction} context/compaction "
                 f"({100 * _compaction / len(PARAMETERS):.0f}%). Removed: {REMOVED}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary())
