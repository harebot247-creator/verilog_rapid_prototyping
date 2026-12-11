#!/usr/bin/env python3
"""Minimal tool-calling agent for a local llama-server (OpenAI chat endpoint).

Runs inside convert.py's bubblewrap sandbox, so its tools have exactly the
agent's view of the machine. Standard library only: the sandbox sees the system
python, not the project venv. Prints one JSON event per line on stdout; the
parent (custom_harness/run.py) turns those into the run records. Diagnostics go
to stderr.

Settings (custom_harness/settings.yaml plus a variant's local: overrides)
arrive as one JSON argument; settings.yaml documents each one.

Between compactions the conversation is append-only: llama-server reuses its KV
cache only for an unchanged prefix, so history is never edited. When a turn's
prompt plus output reaches compact_at * context_size, the model writes notes
(tools off) and the conversation restarts from the task plus those notes.

context_size is a hard cap: the conversation never holds more tokens than that.
The optimizer sets it to the run's llama-server slot's whole context (the server
runs without -kvu, so each slot owns a fixed n_ctx).
Every request's max_tokens is the cap minus the prompt, which is the server's
exact count at the last response plus a deliberately high estimate (3 chars per
token) for anything appended since. Tool output is clipped to fit. A lost
connection or a 5xx (server crashed, restarting, still loading) is retried until
the server answers; convert.py --time-limit is the only clock. The exceptions:
llama-server's "Context size has been exceeded" means the conversation outgrew
its own slot, which retrying cannot fix (context_limit), and the same 5xx answer
SAME_ERROR_LIMIT times in a row means the request itself is bad (server_error).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SYSTEM = """You are an autonomous engineering agent working in {cwd}. No human will \
reply until you finish: do not ask questions, decide and act. Use the tools to \
inspect, edit and run things. When the task is complete, reply with a short \
summary and no tool call; that ends the session."""

SYSTEM_EVAL = """You are an autonomous engineering agent working in {cwd}. No human \
will reply until you finish: do not ask questions, decide and act. Your only tools \
are the ones provided: sim and synth (the evaluator commands described in the task, \
taking the same arguments), and file tools: write and edit under rtl/, read under \
rtl/, IO/ and python/ and TOOL_GUIDE.md. There is no shell, so vivado, xsim, vtcl and other commands mentioned \
in the task are unavailable{vivado}. When the task is complete, reply with a short \
summary and no tool call; that ends the session."""
SYSTEM_VIVADO = (", except through vivado_tcl, which runs Tcl in a persistent Vivado session "
                 "(the task's vtcl), from the conversion root")
SYSTEM_CONTEXT = """

Your context holds {cap} tokens in all (task, your reasoning, tool results). When it \
reaches {threshold} tokens it is cleared and you continue from notes you write then."""

COMPACT = {
    "free": """Your context is nearly full and is about to be cleared. Write the notes \
you will continue from; they replace everything above except the original task. \
Include: what is done and the state of each file you wrote, every measurement \
you have obtained (exact numbers), what failed and why, what you were in the \
middle of, and the exact next steps. Be specific: paths, commands, numbers. Do \
not call tools.""",
    "template": """Your context is nearly full and is about to be cleared. Write the \
notes you will continue from, using exactly these headings; they replace everything \
above except the original task. Do not call tools.

## Files
Each file you wrote, one line each: path, what it contains, whether it is current.
## Measurements
Every sim and synth result so far, newest last, with exact numbers (precision bits \
or mismatches, cycles/sample, latency, LUT, DSP, RAM, Fmax) and the design change \
each one measured.
## Problems
What failed and the cause, if known.
## Next
The single next step, then the ones after it.""",
    "minimal": """Your context is about to be cleared. Write at most ten lines of notes to \
continue from: the files, the latest measurements with exact numbers, and the next step. \
Do not call tools.""",
}

RESUMED = """Your context was cleared to free space. These are the notes you wrote \
just before; continue the task from them. Your context holds {cap} tokens in all: keep \
each response's reasoning short enough to leave room to act with a tool call.

{notes}"""

NUDGE = """Before finishing: make one more focused attempt to improve the design \
(precision, cycles/sample, LUT/DSP/BRAM or routed Fmax), measure it with sim and synth, \
and keep whichever version measures better. Then finish with a short report."""

CONTEXT_NOTICE = "[context: {used}/{cap} tok, {left} before compaction]"

CUT_OFF = """Your last response reached the {limit}-token output limit and was cut \
off. Continue from where it stopped; keep your reasoning brief and act with a tool call."""

FILE_TOOLS = [
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Create or overwrite a file with the given content (parent directories "
                       "are created).",
        "parameters": {"type": "object", "required": ["path", "content"],
                       "properties": {"path": {"type": "string"},
                                      "content": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "Replace one exact occurrence of old_text with new_text in a file. "
                       "old_text must occur exactly once.",
        "parameters": {"type": "object", "required": ["path", "old_text", "new_text"],
                       "properties": {"path": {"type": "string"},
                                      "old_text": {"type": "string"},
                                      "new_text": {"type": "string"}}}}},
]
BASH = {"type": "function", "function": {
    "name": "bash",
    "description": "Run a bash command in the working directory and return its combined "
                   "stdout/stderr and exit status. Commands run to completion.",
    "parameters": {"type": "object", "required": ["command"],
                   "properties": {"command": {"type": "string"}}}}}
VIVADO_TCL = {"type": "function", "function": {
    "name": "vivado_tcl",
    "description": "Run Tcl code in a persistent Vivado session (vtcl) from the conversion "
                   "root and return its output. State persists between calls in the same "
                   "session; see TOOL_GUIDE.md.",
    "parameters": {"type": "object", "required": ["code"],
                   "properties": {"code": {"type": "string"},
                                  "session": {"type": "string",
                                              "description": "session name (default main)"}}}}}
EVAL = [
    {"type": "function", "function": {
        "name": "sim",
        "description": "Run the sim evaluator on rtl/ and return its report. args are the "
                       "command-line options, e.g. '' or '--samples 1000' or '--drain-stall 20'.",
        "parameters": {"type": "object", "required": ["args"],
                       "properties": {"args": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "synth",
        "description": "Run the synth evaluator on rtl/ and return its report. args are the "
                       "command-line options, e.g. '' or '--implement' or '--paths 5'.",
        "parameters": {"type": "object", "required": ["args"],
                       "properties": {"args": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a file under rtl/, IO/, python/ or evaluator/ (or TOOL_GUIDE.md), "
                       "or list a directory there.",
        "parameters": {"type": "object", "required": ["path"],
                       "properties": {"path": {"type": "string"}}}}},
]
# Report lines a short tool output keeps from sim/synth (plus errors).
KEEP = re.compile(r"^(stream|throughput|latency|bits of precision|RMS error|output group|"
                  r"LUT|DSP|RAM|FF|Fmax|timing stage|evaluation time|  output value|"
                  r"\[evaluation service\])|error|ERROR|Error|mismatch|expected", re.M)
SHORT_LIMIT = 4000
# Characters per token assumed for text the server has not counted yet. Real
# prompts run at ~4.2 here; 3 overestimates, so a request never overruns the cap.
CHARS_PER_TOKEN = 3
# A request must reuse the previous request's whole prompt from the server's cache,
# less this many tokens (llama-server keeps a checkpoint 4 tokens before a prompt's
# end, so a changed last reply rewinds to there). Anything less ends the run as
# "cache_miss"; CACHE_SETTINGS are recorded with it to trace which setting did it.
CACHE_SLACK = 16
# Early-kill guards (2026-11-12, from 222 recorded runs): a single response never
# generated more than 7,464 tokens in a run that reached accuracy (p99 2,119), while
# runs that died at the context limit generated up to 13k in one.
# guard_request_minutes is NOT a time limit on a request: a request may take hours
# at the server's chosen parallelism (batch conversion_optimize_011 had 31 that took
# over an hour and succeeded). It is how long the run's own pinned llama-server
# slot may sit idle (/slots is_processing false) while the request is unanswered:
# the server is then not working on it at all, and it is lost (request_lost).
# Without a pinned slot there is nothing to watch and requests wait forever.
# Settings guard_max_tokens / guard_request_minutes (None: off) override these.
GUARD_MAX_TOKENS = 6144
GUARD_REQUEST_MINUTES = 10
# Identical 5xx answers in a row after which the request is taken as rejected (it
# can never succeed: e.g. a chat-template error on the history) rather than the
# server being down. A crashed or restarting server refuses connections instead.
SAME_ERROR_LIMIT = 5
CACHE_SETTINGS = ("preserve_thinking", "thinking", "reasoning_effort", "compaction_mode", "keep_recent",
                  "context_notice", "budget_notice", "tool_output", "tool_output_share", "max_tokens_per_turn",
                  "continue_nudges", "context_size", "compact_at")
# Fewest output tokens worth asking for; below this the conversation compacts.
MIN_ROOM = 512
# Defaults for settings that older settings files lack (the harness as it was
# before each setting existed).
DEFAULTS = {"tool_output_share": 0.2, "reasoning_tail": 3000, "compaction_mode": "notes",
            "notes_thinking": True, "notes_max_tokens": None, "keep_recent": 0,
            "context_notice": "none", "compact_extra": [], "resume_extra": [],
            "continue_nudges": 0, "eval_vivado": False,
            "guard_max_tokens": GUARD_MAX_TOKENS, "guard_request_minutes": GUARD_REQUEST_MINUTES}
# Shortened tool output (compaction_mode elide_first).
ELIDED = 200


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head, tail = limit // 3, limit - limit // 3
    return (f"{text[:head]}\n[... {len(text) - head - tail} characters omitted ...]\n"
            f"{text[-tail:]}")


def shorten(text: str) -> str:
    """The measurement and error lines of an evaluator report."""
    kept = [line for line in text.splitlines() if KEEP.search(line)]
    return "\n".join(kept) if kept else text


def inside(path: str, roots: tuple[str, ...]) -> str:
    """path, if it resolves under one of the conversion's subdirectories ``roots``."""
    real = os.path.realpath(path)
    if not any(real == os.path.realpath(root) or real.startswith(os.path.realpath(root) + os.sep)
               for root in roots):
        raise PermissionError(f"{path} is outside {' or '.join(r + '/' for r in roots)}")
    return path


def run(command: list[str]) -> tuple[str, int]:
    done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace")
    return done.stdout, done.returncode


def call_tool(name: str, given: dict, settings: dict) -> tuple[str, bool]:
    """(output, is_error)"""
    short = settings["tool_output"] == "short"
    limit = min(SHORT_LIMIT if short else int(settings["tool_output_limit"]),
                int(settings["context_size"] * settings["tool_output_share"] * CHARS_PER_TOKEN))
    eval_only = settings["tools"] == "eval"
    if name == "bash" and not eval_only:
        output, code = run(["bash", "-c", given["command"]])
        return clip(f"{output}\n[exit status {code}]", limit), code != 0
    if name in ("sim", "synth") and eval_only:
        output, code = run([name, *shlex.split(given.get("args") or "")])
        return clip(f"{shorten(output) if short else output}\n[exit status {code}]", limit), code != 0
    if name == "vivado_tcl" and eval_only and settings["eval_vivado"]:
        output, code = run(["vtcl", "-s", given.get("session") or "main", given["code"]])
        return clip(f"{output}\n[exit status {code}]", limit), code != 0
    if name == "read_file" and eval_only:
        readable = ("rtl", "IO", "python", "evaluator", "TOOL_GUIDE.md") + (("ip",) if settings["eval_vivado"] else ())
        path = inside(given["path"], readable)
        if os.path.isdir(path):
            return "\n".join(sorted(os.listdir(path))) or "(empty)", False
        with open(path, errors="replace") as stream:
            return clip(stream.read(), limit), False
    if name == "write_file":
        path = inside(given["path"], ("rtl",)) if eval_only else given["path"]
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w") as stream:
            stream.write(given["content"])
        return f"wrote {len(given['content'])} characters to {path}", False
    if name == "edit_file":
        path = inside(given["path"], ("rtl",)) if eval_only else given["path"]
        with open(path) as stream:
            text = stream.read()
        count = text.count(given["old_text"])
        if count != 1:
            return f"old_text occurs {count} times in {path}; it must occur exactly once", True
        with open(path, "w") as stream:
            stream.write(text.replace(given["old_text"], given["new_text"]))
        return f"edited {path}", False
    return f"unknown tool {name}", True


class RequestLost(Exception):
    """The run's slot sat idle for the guard's whole span while a request waited."""


class SlotFull(Exception):
    """The conversation outgrew its slot's context: retrying cannot succeed."""


class Rejected(Exception):
    """The server gave the same 5xx answer SAME_ERROR_LIMIT times: the request itself is bad."""


def slot_watcher(base_url: str):
    """A function telling whether the server is working on the run's pinned slot
    (True/False; None when unknown), or None when the run has no pinned slot. It
    asks the proxy (custom_harness/proxy.py /proxy/slot/N), which reads llama-server's
    /slots without writing anything to the run's request log."""
    parts = urllib.parse.urlsplit(base_url)
    found = re.search(r"/slot/(\d+)/-", parts.path)
    if not found:
        return None
    url = f"{parts.scheme}://{parts.netloc}/proxy/slot/{found.group(1)}"

    def busy() -> bool | None:
        try:
            with urllib.request.urlopen(url, timeout=30) as reply:
                state = json.load(reply).get("is_processing")
        except (OSError, ValueError):
            return None
        return state if isinstance(state, bool) else None
    return busy


def post(url: str, request: bytes, idle_limit: float | None, busy) -> dict:
    """One HTTP request, answered whenever the server answers. With a watcher
    (busy) and idle_limit seconds, the request is given up (RequestLost) only
    when the server is not processing the run's slot for that whole span."""
    def call():
        with urllib.request.urlopen(urllib.request.Request(
                url, request, {"Content-Type": "application/json"})) as reply:
            return json.load(reply)
    if not idle_limit or busy is None:
        return call()
    outcome: dict = {}

    def work():
        try:
            outcome["reply"] = call()
        except BaseException as error:  # handed to the waiting thread
            outcome["error"] = error
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    idle_since = None
    poll = min(60.0, max(idle_limit / 4, 0.05))
    while True:
        worker.join(poll)
        if not worker.is_alive():
            break
        if busy() is False:
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since >= idle_limit:
                raise RequestLost(f"the run's slot was idle for {idle_limit / 60:g} min "
                                  "with the request unanswered")
        else:
            idle_since = None
    if "error" in outcome:
        raise outcome["error"]
    return outcome["reply"]


def chat(url: str, body: dict, idle_limit: float | None = None, busy=None) -> dict:
    """One completion, retried until the server answers. See post() for idle_limit."""
    request = json.dumps(body).encode()
    attempt = same = 0
    last = None
    while True:
        try:
            return post(url, request, idle_limit, busy)
        except urllib.error.HTTPError as error:
            if error.code < 500:
                raise
            detail = error.read().decode(errors="replace")
            reason = f"HTTP {error.code}: {detail[:300]}"
            if "Context size has been exceeded" in detail:
                # The run's slot owns a fixed context; the conversation outgrew it.
                raise SlotFull(reason) from error
            same = same + 1 if detail == last else 1
            last = detail
            if same >= SAME_ERROR_LIMIT:
                raise Rejected(reason) from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            reason = f"{type(error).__name__}: {error}"
            same, last = 0, None
        attempt += 1
        wait = min(60, 5 * attempt)
        emit({"type": "retry", "attempt": attempt, "wait_seconds": wait, "reason": reason})
        time.sleep(wait)


def resent(message: dict, preserve_thinking: bool) -> dict:
    """The assistant message as the next request carries it. Resending exactly what
    the server returned (reasoning included) re-renders to the tokens it generated,
    so the server reuses its whole cache (test_reuse.py checks this);
    preserve_thinking: false drops the reasoning to keep the context small."""
    keys = ("content", "reasoning_content", "tool_calls") if preserve_thinking else ("content", "tool_calls")
    return {"role": "assistant", **{key: message[key] for key in keys if message.get(key) is not None}}


def size(reply: dict) -> int:
    """Tokens the conversation held after this response."""
    timings, usage = reply.get("timings") or {}, reply.get("usage") or {}
    if "prompt_n" in timings:
        return timings["prompt_n"] + timings.get("cache_n", 0) + timings.get("predicted_n", 0)
    return usage.get("total_tokens", 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True, help="settings as JSON")
    parser.add_argument("prompt")
    args = parser.parse_args()
    settings = {**DEFAULTS, **json.loads(args.settings)}

    url = settings["base_url"].rstrip("/") + "/chat/completions"
    watcher = slot_watcher(settings["base_url"])
    cap = int(settings["context_size"])
    threshold = settings["compact_at"] * cap
    eval_only = settings["tools"] == "eval"
    vivado = SYSTEM_VIVADO if settings["eval_vivado"] else ""
    system = (SYSTEM_EVAL.format(cwd=os.getcwd(), vivado=vivado) if eval_only
              else SYSTEM.format(cwd=os.getcwd()))
    if settings["context_notice"] == "with_system":
        system += SYSTEM_CONTEXT.format(cap=cap, threshold=int(threshold))
    task = [{"role": "system", "content": system}, {"role": "user", "content": args.prompt}]
    messages = list(task)
    tools = ([*EVAL, *FILE_TOOLS, VIVADO_TCL] if settings["eval_vivado"] else [*EVAL, *FILE_TOOLS]) \
        if eval_only else [BASH, *FILE_TOOLS]
    body = {"messages": messages, "stream": False, "tools": tools,
            "chat_template_kwargs": ({"enable_thinking": True,
                                      "reasoning_effort": settings["reasoning_effort"]}
                                     if settings["thinking"] else {"enable_thinking": False})}
    if settings.get("model"):
        body["model"] = settings["model"]
    if settings.get("temperature") is not None:
        body["temperature"] = settings["temperature"]
    per_turn = settings.get("max_tokens_per_turn") or cap

    def chars(items) -> int:
        return len(json.dumps(items))

    # Server-counted tokens at the last response, and the messages after it.
    counted, counted_upto = 0, 0

    def estimate(extra: list[dict] = ()) -> int:
        """Tokens of the next prompt: exact up to the last response, high beyond it."""
        if counted_upto == 0:  # nothing counted yet: estimate everything
            return (chars(messages) + chars(body["tools"]) + chars(list(extra))) // CHARS_PER_TOKEN
        return counted + (chars(messages[counted_upto:]) + chars(list(extra))) // CHARS_PER_TOKEN

    class Refused(Exception):
        """The server refused a compaction request as too long."""

    # Prompt tokens of the previous request: the next one must reuse them from the
    # server's cache (CACHE_SLACK covers the checkpoint the server keeps just before
    # a prompt's end). None after compaction, the only thing allowed to rewrite history.
    previous_prompt: int | None = None

    def ask(payload: dict, turn: int, prompt_tokens: int, compaction: bool = False,
            limit: int | None = None) -> dict | None:
        """One request under the cap; None after emitting the run's end. A
        compaction request refused as too long raises Refused instead."""
        nonlocal previous_prompt
        room = cap - prompt_tokens
        allowed = min(limit or per_turn, room)
        guard = settings.get("guard_max_tokens")
        guarded = guard is not None and guard < allowed  # the guard, not the design, sets the cap
        minutes = settings.get("guard_request_minutes")
        try:
            reply = chat(url, {**payload, "max_tokens": max(1, min(allowed, guard) if guarded else allowed)},
                         idle_limit=minutes * 60 if minutes else None, busy=watcher)
        except RequestLost as error:
            emit({"type": "done", "status": "request_lost", "turn": turn, "compaction_request": compaction,
                  "detail": f"turn {turn}: {error}"})
            return None
        except Rejected as error:
            emit({"type": "done", "status": "server_error", "turn": turn, "compaction_request": compaction,
                  "detail": f"turn {turn}: the server rejected the request {SAME_ERROR_LIMIT} times "
                            f"alike: {error}"})
            return None
        except SlotFull as error:
            emit({"type": "done", "status": "context_limit", "turn": turn,
                  "detail": f"the conversation outgrew its slot's context: {error}"})
            return None
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            if compaction and "context" in detail.lower():
                raise Refused(detail) from error
            status = "context_limit" if "context" in detail.lower() else "server_error"
            emit({"type": "done", "status": status, "turn": turn,
                  "http_status": error.code, "detail": detail})
            return None
        timings = reply.get("timings") or {}
        reused, computed = timings.get("cache_n", 0), timings.get("prompt_n", 0)
        if previous_prompt is not None and reused < previous_prompt - CACHE_SLACK:
            # The history sent differs from what the server holds well before the newly
            # added messages, so it re-prefilled them: a harness design (or setting) that
            # breaks the prompt cache. Ended as a failure so the optimizer scores it as
            # one and never mistakes the slowdown for the configuration's real cost.
            emit({"type": "done", "status": "cache_miss", "turn": turn, "compaction_request": compaction,
                  "detail": (f"turn {turn}: the server reused {reused} prompt tokens, but the previous "
                             f"request's prompt was {previous_prompt} tokens and only messages after it "
                             f"were added; {previous_prompt - reused} tokens were prefilled again"),
                  "reused": reused, "expected_at_least": previous_prompt - CACHE_SLACK,
                  "prompt_total": reused + computed,
                  "settings": {key: settings.get(key) for key in CACHE_SETTINGS}})
            return None
        previous_prompt = reused + computed
        if guarded and not compaction and reply["choices"][0].get("finish_reason") == "length":
            # one response ran to the guard: in recorded runs only failing ones ever did
            emit({"type": "done", "status": "runaway_output", "turn": turn,
                  "detail": f"turn {turn}: one response generated {timings.get('predicted_n', guard)} tokens "
                            f"and was still going (guard {guard})",
                  "settings": {key: settings.get(key) for key in CACHE_SETTINGS}})
            return None
        return reply

    notes_room = max(MIN_ROOM, int(cap - threshold))

    def shrink(tail: dict) -> dict:
        """Make the conversation plus ``tail`` leave notes_room under the cap.
        Never fails: the last resort is the task alone. Returns what it dropped."""
        nonlocal counted_upto
        dropped = {"tool_outputs": 0, "reasoning": 0, "messages": 0, "reset": False}

        def fits() -> bool:
            return estimate([tail]) <= cap - notes_room

        history = messages[len(task):]
        for message in reversed(history):  # 1. long tool outputs, newest first
            if fits():
                return dropped
            if message["role"] == "tool" and len(message["content"]) > 400:
                message["content"] = (message["content"][:300]
                                      + "\n[rest of this output dropped: no room in the context]")
                dropped["tool_outputs"] += 1
                counted_upto = 0  # the server's count no longer applies
        thinking = [m for m in history if m["role"] == "assistant" and m.get("reasoning_content")]
        for index, message in enumerate(thinking):  # 2. reasoning, oldest first
            if fits():
                return dropped
            reasoning = message.pop("reasoning_content")
            if index == len(thinking) - 1:  # the newest keeps its end as visible text
                tail_chars = int(settings["reasoning_tail"])
                if tail_chars:
                    message["content"] = ((message.get("content") or "")
                                          + "\n[the end of my reasoning, kept when the rest was "
                                            "dropped for room]\n..." + reasoning[-tail_chars:]).strip()
            dropped["reasoning"] += 1
            counted_upto = 0
        while not fits() and len(messages) > len(task) + 1:  # 3. oldest exchanges
            del messages[len(task)]
            while len(messages) > len(task) and messages[len(task)]["role"] == "tool":
                del messages[len(task)]
            dropped["messages"] += 1
            counted_upto = 0
        if not fits():  # 4. one message too large to keep at all
            messages[:] = list(task)
            dropped["reset"] = True
            counted_upto = 0
        return dropped

    def exchanges() -> list[list[dict]]:
        """The history after the task as [assistant message, its tool results...]."""
        groups: list[list[dict]] = []
        for message in messages[len(task):]:
            if message["role"] == "assistant" or not groups:
                groups.append([message])
            else:
                groups[-1].append(message)
        return groups

    def elide(turn: int, number: int) -> bool:
        """compaction_mode elide_first: shorten tool outputs older than the last
        two exchanges, without a model call. True if that freed enough room."""
        nonlocal counted_upto
        shortened = 0
        for group in exchanges()[:-2]:
            for message in group:
                if message["role"] == "tool" and len(message["content"]) > ELIDED:
                    message["content"] = (message["content"][:ELIDED]
                                          + "\n[rest of this older output removed to save context]")
                    shortened += 1
        if shortened:
            counted_upto = 0
        enough = estimate() <= 0.6 * threshold
        emit({"type": "elide", "turn": turn, "compaction": number, "shortened": shortened,
              "context_estimate": estimate(), "enough": enough})
        return enough

    def compact(turn: int, number: int) -> bool:
        """Replace the conversation with the model's notes. Always makes room;
        False only when the run ended for another reason (server error)."""
        nonlocal counted, counted_upto, previous_prompt
        previous_prompt = None  # compaction may rewrite history: no reuse is expected
        if settings["compaction_mode"] == "elide_first" and elide(turn, number):
            return True
        recent = [m for group in exchanges()[-settings["keep_recent"]:] for m in group] \
            if settings["keep_recent"] else []
        request = " ".join([COMPACT[settings["compaction_notes"]], *settings["compact_extra"]])
        prompt = {"role": "user", "content": request}
        dropped = shrink(prompt)
        if any(dropped.values()):
            emit({"type": "shrink", "turn": turn, "compaction": number, "dropped": dropped})
        notes = ""
        if len(messages) > len(task):  # something left to take notes on
            payload = {**body, "messages": [*messages, prompt], "tool_choice": "none"}
            attempts = [("thinking", payload)] if settings["thinking"] and settings["notes_thinking"] else []
            attempts.append(("no_thinking", {**payload, "chat_template_kwargs": {"enable_thinking": False}}))
            for attempt, attempt_payload in attempts:
                previous_prompt = None  # the retry without thinking changes the system text
                try:
                    reply = ask(attempt_payload, turn, estimate([prompt]), compaction=True,
                                limit=settings["notes_max_tokens"])
                except Refused as error:
                    emit({"type": "shrink", "turn": turn, "compaction": number,
                          "dropped": {"reset": True}, "detail": "notes request refused: " + str(error)[:300]})
                    break
                if reply is None:
                    return False
                emit({"type": "response", "turn": turn, "compaction": number, "attempt": attempt,
                      "finish_reason": reply["choices"][0].get("finish_reason"),
                      "message": reply["choices"][0]["message"], "usage": reply.get("usage"),
                      "timings": reply.get("timings"), "model": reply.get("model"),
                      "context_tokens": size(reply)})
                notes = (reply["choices"][0]["message"].get("content") or "").strip()
                if notes:  # empty: reasoning used all the room; ask again without it
                    break
        resumed = RESUMED.format(cap=cap, notes=notes or "(no notes could be written; your "
                                 "files in rtl/ and IO/ hold your work so far)")
        if settings["resume_extra"]:
            resumed += "\n\n" + " ".join(settings["resume_extra"])
        messages[:] = [*task, {"role": "user", "content": resumed}]
        counted, counted_upto = 0, 0
        previous_prompt = None  # the conversation restarts from the task
        # keep_recent: the newest exchanges verbatim, as many as fit well under
        # the compaction point (an assistant turn always with its tool results).
        while recent and estimate(recent) > 0.6 * threshold:
            cut = next((i for i, m in enumerate(recent[1:], 1) if m["role"] == "assistant"), len(recent))
            recent = recent[cut:]
        messages.extend(recent)
        return True

    turn = compactions = 0
    nudges_left = int(settings["continue_nudges"])
    started = time.monotonic()
    while True:
        turn += 1
        prompt_tokens = estimate()
        compactable = len(messages) > len(task) + 1 or (len(messages) > len(task)
                                                        and messages[-1]["role"] == "tool")
        if compactable and (prompt_tokens >= threshold or cap - prompt_tokens < MIN_ROOM):
            compactions += 1
            if not compact(turn, compactions):
                return 1
            continue
        if cap - prompt_tokens < MIN_ROOM:
            emit({"type": "done", "status": "context_limit", "turn": turn,
                  "detail": f"the task alone needs ~{prompt_tokens} of the {cap}-token cap"})
            return 1
        reply = ask(body, turn, prompt_tokens)
        if reply is None:
            return 1
        choice = reply["choices"][0]
        message = choice["message"]
        emit({"type": "response", "turn": turn, "finish_reason": choice.get("finish_reason"),
              "message": message, "usage": reply.get("usage"), "timings": reply.get("timings"),
              "model": reply.get("model"), "context_tokens": size(reply),
              "prompt_estimate": prompt_tokens})
        messages.append(resent(message, settings["preserve_thinking"]))
        if settings["preserve_thinking"]:
            counted, counted_upto = size(reply), len(messages)
        else:  # the dropped reasoning was counted; count from before this turn
            counted_upto = len(messages) - 1
            counted = size(reply) - (reply.get("timings") or {}).get("predicted_n", 0)
        calls = message.get("tool_calls") or []
        if not calls and choice.get("finish_reason") == "length":
            # Cut off by the per-turn cap or by the context cap; the next loop
            # compacts if the context is what ran out.
            messages.append({"role": "user", "content": CUT_OFF.format(
                limit=min(per_turn, cap - prompt_tokens))})
            continue
        if not calls and nudges_left > 0:
            nudges_left -= 1
            emit({"type": "nudge", "turn": turn, "remaining": nudges_left})
            messages.append({"role": "user", "content": NUDGE})
            continue
        if not calls:
            emit({"type": "done", "status": "completed" if choice.get("finish_reason") == "stop"
                  else choice.get("finish_reason") or "completed", "turn": turn})
            return 0
        notice = ""
        if settings.get("budget_notice"):
            notice = (f"\n[harness: turn {turn}; context {size(reply)} of {cap} tokens, "
                      f"cleared at {int(threshold)}; {int(time.monotonic() - started) // 60} "
                      f"min elapsed]")
        for index, call in enumerate(calls):
            name = call["function"]["name"]
            try:
                given = json.loads(call["function"].get("arguments") or "{}")
            except ValueError as error:
                # Usually a call cut off by max_tokens mid-string. The history must
                # not keep it: llama-server parses every tool call it is sent and
                # answers each later request with HTTP 500, so the run could never
                # continue (12 runs of conversion_optimize_011 retried for hours).
                # Replacing it only changes tokens after the server's cached
                # prompt, so the prompt cache is unaffected.
                given = call["function"].get("arguments")
                call["function"]["arguments"] = "{}"
                cut = choice.get("finish_reason") == "length"
                output = (f"bad arguments: {error!r}"
                          + ("; the call was cut off at the output limit, so nothing was done. "
                             "Write large files in several smaller edits." if cut else ""))
                failed = True
                emit({"type": "tool", "turn": turn, "id": call.get("id"), "name": name,
                      "arguments": given, "output": output, "is_error": failed})
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": output + (notice if index == len(calls) - 1 else "")})
                continue
            try:
                output, failed = call_tool(name, given, settings)
            except (ValueError, KeyError, TypeError) as error:
                given, output, failed = call["function"].get("arguments"), f"bad arguments: {error!r}", True
            except OSError as error:
                output, failed = f"{type(error).__name__}: {error}", True
            emit({"type": "tool", "turn": turn, "id": call.get("id"), "name": name,
                  "arguments": given, "output": output, "is_error": failed})
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": output + (notice if index == len(calls) - 1 else "")})
        if settings["context_notice"] != "none":
            used = estimate()
            messages[-1]["content"] += "\n" + CONTEXT_NOTICE.format(
                used=used, cap=cap, left=max(0, int(threshold) - used))


if __name__ == "__main__":
    sys.exit(main())
