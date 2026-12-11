"""Disk checkpoints of a harness's shared prompt prefix (llama-server slot save/restore).

Every run of one harness starts with the same text (system prompt, tool
definitions) up to the first place its own run folder is named (the working
directory in the environment block). With hybrid models (recurrent layers,
e.g. Qwen3.x Next) llama-server cannot reuse part of another run's cache: their
state cannot be rolled back, so across runs the server reused 0 tokens
(custom_harness/experiments/prompt_cache_poc.py, 2026-11-14). A slot saved with
exactly that prefix, restored before a run's first request, removes it from that
request's prefill (81-98% of the first prompt for Claude Code, Qwen Code, Codex).

Opt-in per run: the proxy acts only for a run folder holding MARKER (written
by custom_harness/experiments/baselines.py before launch). For such a run:

- until one request has been handled, each generation request is rendered with
  the server's chat template and tokenized; the prefix is the tokens before the
  run folder's path, if at least MIN_TOKENS long (smaller side requests pass by);
- if a checkpoint of exactly those tokens exists (same model), it is restored
  into the run's slot (action "restored");
- otherwise the run builds it: the prefix is prefilled into its own slot and
  saved, once (action "built"). The run loses nothing, because its request
  then reuses that prefill. A lock file stops two runs building the same file.

Nothing else is ever saved: one file per distinct prefix (harness version x
model), never mid-run state. The outcome is written into MARKER, which also
stops later requests of the run from being touched (a restore after the first
request would replace the run's own cached conversation).

The server needs --slot-save-path pointing at the proxy's --slot-dir
(default .llm_slots in this repository); without it the run is marked
"unavailable" and served normally.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

MARKER = "prefix_cache.json"
MIN_TOKENS = 2048
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def as_chat(body: dict) -> dict:
    """A chat-completions body for /apply-template; a Responses-API request
    (Codex) is converted the way llama-server converts it (instructions first as
    the system message; input messages in order; function tools). Checked
    2026-11-14: the tokens match what /v1/responses then reuses from the cache."""
    if "messages" in body:
        return {key: body[key] for key in ("messages", "tools", "tool_choice", "chat_template_kwargs")
                if key in body}
    messages = [{"role": "system", "content": body["instructions"]}] if body.get("instructions") else []
    for item in body.get("input", []):
        if isinstance(item, dict) and item.get("type", "message") == "message":
            content = item.get("content")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            messages.append({"role": item["role"], "content": content})
    tools = [{"type": "function", "function": {key: tool[key] for key in
                                               ("name", "description", "parameters") if key in tool}}
             for tool in body.get("tools", []) if isinstance(tool, dict) and tool.get("type") == "function"]
    return {"messages": messages, **({"tools": tools} if tools else {})}


def call(upstream: str, path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(upstream + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request) as reply:
        return json.load(reply)


def tokenize(upstream: str, text: str) -> list[int]:
    return call(upstream, "/tokenize", {"content": text, "add_special": False,
                                        "parse_special": True})["tokens"]


def shared_prefix(upstream: str, body: dict, folder: Path) -> list[int] | None:
    """The request's tokens before the first mention of its run folder."""
    prompt = call(upstream, "/apply-template", as_chat(body))["prompt"]
    cut = prompt.find(str(folder))
    if cut <= 0:
        return None
    full, head = tokenize(upstream, prompt), tokenize(upstream, prompt[:cut])
    # The last token of the cut text can merge differently in the full prompt.
    count = next((i for i, (a, b) in enumerate(zip(head, full)) if a != b), min(len(head), len(full)))
    return full[:count] if count >= MIN_TOKENS else None


def checkpoint_name(model: str, tokens: list[int]) -> str:
    digest = hashlib.sha256(json.dumps([model, tokens]).encode()).hexdigest()[:20]
    return f"prefix-{digest}.bin"


def prepare(upstream: str, slot_dir: Path, folder: Path, slot: int, body: dict) -> dict | None:
    """Restore or build the run's prefix checkpoint before its request goes
    upstream (see the module docstring). Returns what was done, or None when the
    run did not opt in or was already handled."""
    marker = folder / MARKER
    with _guard:
        lock = _locks.setdefault(str(folder), threading.Lock())
    with lock:  # a run's concurrent first requests: one handles it
        try:
            state = json.loads(marker.read_text())
        except (OSError, ValueError):
            return None  # not opted in
        if state.get("action"):
            return None
        started = time.monotonic()
        try:
            outcome = _prepare(upstream, slot_dir, folder, slot, body)
        except Exception as error:  # never let the cache break the run's request
            outcome = {"action": "error", "error": f"{type(error).__name__}: {error}"[:300]}
        if outcome is None:
            return None  # this request has no usable prefix; try the next one
        outcome["seconds"] = round(time.monotonic() - started, 3)
        marker.write_text(json.dumps({**state, **outcome}, indent=1) + "\n")
        return outcome


def _prepare(upstream: str, slot_dir: Path, folder: Path, slot: int, body: dict) -> dict | None:
    tokens = shared_prefix(upstream, body, folder)
    if tokens is None:
        return None
    model = call(upstream, "/props").get("model_path", "")
    name = checkpoint_name(model, tokens)
    path, meta = slot_dir / name, slot_dir / (name[:-4] + ".json")
    base = {"checkpoint": name, "prefix_tokens": len(tokens)}
    if path.exists() and meta.exists():
        restored = call(upstream, f"/slots/{slot}?action=restore", {"filename": name})
        if restored.get("n_restored") == len(tokens):
            return {**base, "action": "restored"}
        return {**base, "action": "restore_mismatch", "n_restored": restored.get("n_restored")}
    try:
        building = os.open(str(slot_dir / (name + ".building")), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return {**base, "action": "miss_being_built"}
    try:
        call(upstream, "/completion", {"prompt": tokens, "id_slot": slot, "n_predict": 0,
                                       "cache_prompt": True})
        try:
            saved = call(upstream, f"/slots/{slot}?action=save", {"filename": name})
        except urllib.error.HTTPError as error:
            return {**base, "action": "unavailable",
                    "error": f"slot save refused (HTTP {error.code}): start llama-server with "
                             f"--slot-save-path {slot_dir}"}
        if not path.exists():
            return {**base, "action": "unavailable",
                    "error": f"saved, but not into {slot_dir}: the server's --slot-save-path differs"}
        meta.write_text(json.dumps({"model": model, "n_tokens": len(tokens), "n_saved": saved.get("n_saved"),
                                    "created_from": str(folder), "tokens": tokens}) + "\n")
        return {**base, "action": "built"}
    finally:
        os.close(building)
        os.unlink(slot_dir / (name + ".building"))
