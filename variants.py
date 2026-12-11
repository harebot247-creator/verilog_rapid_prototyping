"""Opt-in harness variants: ``convert.py --variant FILE.yaml``.

Every option defaults to the harness as it was before variants existed, so a
run without --variant (any harness: Codex, Claude Code, Qwen, Whale, local)
gets exactly the old prompt and sandbox. The variant file holds prompt and
sandbox options (these apply to every harness) and, under ``local:``,
overrides for custom_harness/settings.yaml (the local harness only)::

    planning: none
    targets: design_point
    local:
      reasoning_effort: medium
      context_size: 32768
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent

# option -> (default, allowed values). The default is the pre-variant harness.
OPTIONS = {
    # Prompt: the PLAN.md step.
    "planning": ("full", ("full", "short", "none")),
    # Prompt: the Xilinx IP's measurements for this project (vivado_match only).
    "targets": ("none", ("none", "design_point", "full_ip")),
    # Prompt: reference files pasted into the prompt instead of read by the agent.
    "reference": ("read", ("read", "inline")),
    # Prompt: what to optimise, in what order.
    "objective": ("current", ("current", "match_ip")),
    # Prompt: when the agent should finish (two_more: two improvement attempts
    # after everything is measured).
    "stop": ("open", ("open", "implemented", "two_more")),
    # Workspace: rtl/top.sv starts as a handshake-correct register stage.
    "start_rtl": ("blank", ("blank", "skeleton")),
    # Prompt: one finished conversion of a different project.
    "example": ("none", ("none", "one")),
    # Prompt: iterate on short simulations, full ones at the end.
    "eval_defaults": ("current", ("current", "quick")),
    # Sandbox: full = the original project and the run records are readable;
    # minimal = hidden. Every run gets the evaluator sources in evaluator/.
    "visibility": ("full", ("full", "minimal")),
    # Prompt: Vivado IP cores as building blocks (unmentioned: the prompt says nothing).
    "ip_blocks": ("unmentioned", ("unmentioned", "forbid", "allow", "encourage")),
    # Prompt (with ip_blocks allow/encourage): a menu of Xilinx IP cores the
    # design may use: names and one line each, or also an example CONFIG taken
    # from another vivado_match project. The core under test is never listed.
    "ip_catalog": ("none", ("none", "names", "examples")),
    # Prompt: keep the Timing paragraph.
    "timing_paragraph": (True, (True, False)),
}
# Free-form options: "sentences" is a list of extra sentences for the prompt
# (custom_harness/experiments/space.py holds the optimizer's catalogue).
LISTS = ("sentences",)
DEFAULTS = {**{name: default for name, (default, _) in OPTIONS.items()},
            **{name: [] for name in LISTS}}
# Run records the parent writes inside the conversion; minimal visibility
# mounts an empty file over each so the agent cannot read them.
RECORDS = ("convert.log", "tokens.jsonl", "agent_events.jsonl", "evald.jsonl", "run.json",
           "session.json", "variant.yaml", "vivado_commands.jsonl", "llm_requests.jsonl",
           "optimizer.json")


def load(path: Path | None) -> tuple[dict, dict]:
    """(options with defaults filled in, local settings overrides)."""
    if path is None:
        return dict(DEFAULTS), {}
    given = yaml.safe_load(Path(path).read_text()) or {}
    local = given.pop("local", None) or {}
    for name, value in given.items():
        if name in LISTS:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{path}: {name} must be a list of strings")
            continue
        if name not in OPTIONS:
            raise ValueError(f"{path}: unknown variant option {name!r} "
                             f"(known: {', '.join([*OPTIONS, *LISTS])}, local)")
        if value not in OPTIONS[name][1]:
            raise ValueError(f"{path}: {name} must be one of {', '.join(OPTIONS[name][1])}")
    if not isinstance(local, dict):
        raise ValueError(f"{path}: local must be a mapping of settings.yaml keys")
    return {**DEFAULTS, **given}, local


def ip_targets(project: Path) -> dict | None:
    """The project's row of _ip/results.md beside it, or None outside vivado_match.
    Found from the project, not this file: a batch runs an archived copy."""
    results = project.parent / "_ip" / "results.md"
    if not results.is_file():
        return None
    for line in results.read_text().splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 9 and cells[0] == project.name:
            return {"core": cells[1], "cycles_per_sample": cells[3], "latency": cells[4],
                    "lut": cells[5], "dsp": cells[6], "ram": cells[7], "fmax": cells[8]}
    return None


def prompt_context(options: dict, project: Path) -> dict:
    """Template variables for prompts/convert.md.j2."""
    targets = ip_targets(project) if options["targets"] != "none" or options["objective"] == "match_ip" else None
    if options["targets"] != "none" and targets is None:
        raise ValueError(f"targets: {options['targets']} needs a vivado_match project with an IP "
                         f"row in _ip/results.md beside it; {project.name} has none")
    files = {}
    if options["reference"] == "inline":
        files = {name: (project / name).read_text().rstrip() for name in ("main.py", "params.yaml")}
    example = ((ROOT / "prompts" / "example_conversion.md").read_text()
               if options["example"] == "one" else "")
    return {"opt": options, "ip": targets, "reference_files": files, "example": example,
            "ip_recipe": ip_recipe(options, project)}


def ip_recipe(options: dict, project: Path) -> str:
    if options["ip_blocks"] not in ("allow", "encourage"):
        return ""
    import evald
    text = IP_RECIPE.format(part=part(project))
    cores = sorted(evald.forbidden_cores(project))
    if cores:
        text += (f"\nThe exception is {', '.join(cores)}: this project reproduces that core, so "
                 f"sim and synth refuse a design that contains it.")
    if options["ip_catalog"] != "none":
        text += "\n\n" + ip_menu(project, examples=options["ip_catalog"] == "examples")
    return text


# One line per core the vivado_match catalog has generated and measured with
# these evaluators (so each is known to work in this flow).
CORE_NOTES = {
    "floating_point": "IEEE float add/sub/mul/div/sqrt/compare/convert (and fixed<->float)",
    "xfft": "FFT/IFFT, pipelined or burst radix-2/4, scaled, unscaled or block floating point",
    "fir_compiler": "FIR filters: single/multi-rate, decimation, interpolation, symmetric coefficients",
    "cordic": "sin/cos, atan, magnitude/phase, sqrt, rotate/translate",
    "mult_gen": "integer multipliers (DSP48 or LUT), constant-coefficient multipliers",
    "div_gen": "integer and fractional dividers (radix-2 or high-radix)",
    "cic_compiler": "CIC decimators and interpolators",
    "cmpy": "complex multipliers",
    "ecc": "Hamming SEC/DED encoders and decoders",
    "c_addsub": "adders/subtractors (fabric or DSP48)",
    "convolution": "convolutional encoders",
    "c_accum": "accumulators",
    "dsp_macro": "DSP48 macro: (A+D)*B+C style expressions",
    "dds_compiler": "direct digital synthesis: phase accumulator and sine/cosine tables",
    "c_counter_binary": "binary counters",
    "c_shift_ram": "fixed or variable-length shift registers / delay lines",
    "axis_subset_converter": "AXI-Stream byte/bit remapping",
    "dist_mem_gen": "LUT RAM/ROM",
    "xbip_multadd": "multiply-add A*B+C in DSP48",
    "blk_mem_gen": "block RAM/ROM",
}


def ip_menu(project: Path, examples: bool) -> str:
    """The cores this project may use, never the one it reproduces. Example
    configurations come only from other projects' entries."""
    import evald
    entry = evald.catalog_entry(project)
    catalog = evald._catalogs.get(str(project.parent / "_ip" / "catalog.py"), {})
    forbidden = evald.forbidden_cores(project)
    seen: dict[str, tuple[str, dict]] = {}
    for other in catalog.values():
        parts = [(other.vlnv, other.config)] + [(sub[1], sub[2]) for sub in other.subs]
        for vlnv, config in parts:
            if not vlnv.startswith("xilinx.com:ip:"):
                continue
            name = vlnv.split(":")[2]
            if name in forbidden:
                continue
            own = other.name == project.name
            if name not in seen or (seen[name][1] is None and not own):
                seen[name] = (vlnv, None if own else config)
    # A multi-core project lists its own sub-cores first: they are the parts it needs.
    first = [sub[1].split(":")[2] for sub in getattr(entry, "subs", ())]
    order = sorted(seen, key=lambda name: (name not in first, name))
    lines = ["Xilinx IP cores known to work with these tools (generate with the recipe above):"]
    for name in order:
        vlnv, config = seen[name]
        line = f"- {vlnv}: {CORE_NOTES.get(name, name)}"
        if examples and config:
            # Host paths (coefficient files) are outside the sandbox; leave them out.
            shown = dict([(k, v) for k, v in config.items() if "/" not in str(v)][:8])
            line += "\n    e.g. " + " ".join(f"CONFIG.{k} {v}" for k, v in shown.items())
        lines.append(line)
    return "\n".join(lines)


def part(project: Path) -> str:
    params = yaml.safe_load((project / "params.yaml").read_text()) or {}
    return params.get("part") or "xc7z010clg400-1"


# How to use a Vivado IP core inside the RTL; the vivado_match golden flow
# (Projects/vivado_match/_ip/vm.py) builds its reference netlists the same way.
IP_RECIPE = """\
Vivado IP cores may be used as building blocks. Generate one in a vtcl session:
    create_project -in_memory -part {part}
    create_ip -vlnv xilinx.com:ip:<core>:<version> -module_name ip_<name> -dir ip
    set_property -dict [list CONFIG.<key> <value> ...] [get_ips ip_<name>]
    generate_target {{synthesis}} [get_ips ip_<name>]
    synth_design -top ip_<name> -part {part} -mode out_of_context
    write_verilog -force -mode funcsim rtl/ip_<name>.v
then delete every "(* NotValidForBitStream *)" from the netlist (synthesis refuses
it), wrap the file in `begin_keywords "1364-2005"` ... `end_keywords` (some
netlists use SystemVerilog keywords as names), and instantiate ip_<name> from your
RTL. sim and synth then measure it like any other RTL. report_property
[get_ips ip_<name>] lists a core's CONFIG keys; get_ipdefs lists the cores."""


SKELETON = """\
// Starting point written by the harness: a one-stage register pipeline with a
// correct AXI-Stream handshake (holds data under backpressure, advances only on
// accepted transfers). It passes the input through; replace the marked line
// with the real computation, and change the lanes, widths and pipeline depth
// as your design needs. A decimating design must not emit one output per input.
module top #(
    parameter integer IN_LANES = 1,
    parameter integer OUT_LANES = 1
) (
    input  logic                            aclk,
    input  logic                            aresetn,
    input  logic                            s_axis_tvalid,
    input  logic [IN_LANES * {in_bits} - 1:0]   s_axis_tdata,
    output logic                            s_axis_tready,
    output logic                            m_axis_tvalid,
    output logic [OUT_LANES * {out_bits} - 1:0] m_axis_tdata,
    input  logic                            m_axis_tready
);
    logic [OUT_LANES * {out_bits} - 1:0] result;
    assign result = {signed}(s_axis_tdata);  // <- replace with the computation

    assign s_axis_tready = !m_axis_tvalid || m_axis_tready;

    always_ff @(posedge aclk) begin
        if (!aresetn) begin
            m_axis_tvalid <= 1'b0;
            m_axis_tdata  <= '0;
        end else if (s_axis_tready) begin
            m_axis_tvalid <= s_axis_tvalid;
            if (s_axis_tvalid)
                m_axis_tdata <= result;
        end
    end
endmodule
"""


def prepare(options: dict, project: Path, conversion: Path) -> None:
    """Workspace changes a variant makes before the agent starts."""
    if options["start_rtl"] == "skeleton":
        params = yaml.safe_load((project / "params.yaml").read_text())
        top = conversion / "rtl" / "top.sv"
        if not top.exists():
            top.write_text(SKELETON.format(
                in_bits=params["input"]["bits"], out_bits=params["output"]["bits"],
                signed="$signed" if params["input"].get("signed") else ""))


def hidden(options: dict, conversion: Path) -> list[Path]:
    """Records to hide from the agent. The caller creates each one (empty)
    before the sandbox starts: bubblewrap can only mount over an existing path."""
    if options["visibility"] != "minimal":
        return []
    return [conversion / name for name in RECORDS]


def summary(options: dict) -> dict:
    """Only the options that differ from the pre-variant harness."""
    return {name: value for name, value in options.items() if value != DEFAULTS[name]}

