"""Parent side of the custom harness: run custom_harness/agent.py in the sandbox
and turn its JSON events into the same records as claude_run/codex_run
(agent_events.jsonl, tokens.jsonl, run.json, readable lines in convert.log).

Token counts are the server's own per-response numbers, never estimates.
llama-server's ``timings`` split each prompt into tokens computed now
(``prompt_n``) and tokens reused from the KV cache (``cache_n``); output is
``predicted_n`` (reasoning included; the server does not separate it).
"""
from __future__ import annotations

import json
import math
import queue
import subprocess
import threading
import time
from pathlib import Path

import yaml

SETTINGS = Path(__file__).resolve().parent / "settings.yaml"
KEYS = ("base_url", "model", "context_size", "compact_at", "thinking", "reasoning_effort",
        "tool_output_limit", "tools", "tool_output", "temperature", "preserve_thinking",
        "max_tokens_per_turn", "compaction_notes", "budget_notice", "tool_output_share",
        "reasoning_tail", "compaction_mode", "notes_thinking", "notes_max_tokens", "keep_recent",
        "context_notice", "compact_extra", "resume_extra", "continue_nudges", "eval_vivado")
CHOICES = {"reasoning_effort": ("low", "medium", "high", "xhigh"), "tools": ("bash", "eval"),
           "tool_output": ("full", "short"), "compaction_notes": ("free", "template", "minimal"),
           "compaction_mode": ("notes", "elide_first"),
           "context_notice": ("none", "tool_results", "with_system")}


def load_settings(model: str = "", overrides: dict | None = None) -> dict:
    """settings.yaml, then a variant's local: overrides, then -m local:NAME's model."""
    settings = yaml.safe_load(SETTINGS.read_text())
    missing = [key for key in KEYS if key not in settings]
    if missing:
        raise ValueError(f"{SETTINGS} is missing {', '.join(missing)}")
    unknown = [key for key in overrides or {} if key not in KEYS]
    if unknown:
        raise ValueError(f"unknown local setting(s) {', '.join(unknown)}; known: {', '.join(KEYS)}")
    settings.update(overrides or {})
    for key, allowed in CHOICES.items():
        if settings[key] not in allowed:
            raise ValueError(f"local setting {key} must be one of {', '.join(allowed)}")
    if model:
        settings["model"] = model
    return settings


def counts(event: dict) -> dict:
    """One response -> Codex-style token counts."""
    timings, usage = event.get("timings") or {}, event.get("usage") or {}
    if "prompt_n" in timings:
        cached = timings.get("cache_n", 0)
        return {"inputTokens": timings["prompt_n"] + cached, "cachedInputTokens": cached,
                "outputTokens": timings.get("predicted_n", usage.get("completion_tokens", 0))}
    details = usage.get("prompt_tokens_details") or {}
    return {"inputTokens": usage.get("prompt_tokens", 0),
            "cachedInputTokens": details.get("cached_tokens", 0),
            "outputTokens": usage.get("completion_tokens", 0)}


def server_props(base_url: str) -> dict | None:
    """llama-server /props (model file, context, slots, sampling defaults)."""
    import urllib.request
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(f"{root}/props", timeout=10) as reply:
            props = json.load(reply)
    except (OSError, ValueError):
        return None
    # The chat template is long and fixed per model file; keep everything else.
    return {key: value for key, value in props.items() if key != "chat_template"}


def run(command: list[str], conversion: Path, prompt: str, usage, stop_process, log_path: Path,
        settings: dict) -> tuple[int, dict]:
    started = time.monotonic()
    inbox = queue.Queue()
    result = {"status": "failed", "budget": usage.budget if math.isfinite(usage.budget) else None,
              "settings": settings, "compactions": 0, "retries": 0,
              "weights": dict(zip(("input", "output", "cached"), usage.weights)),
              "server_props": server_props(settings["base_url"])}
    total = {"inputTokens": 0, "cachedInputTokens": 0, "outputTokens": 0}
    seconds = {"prompt_seconds": 0.0, "generation_seconds": 0.0}
    with log_path.open("a") as errors, (conversion / "agent_events.jsonl").open("w") as trace:
        trace.write(json.dumps({"elapsed": 0.0, "direction": "sent",
                                "message": {"type": "prompt", "text": prompt}}) + "\n")

        def note(text):
            minutes, rest = divmod(int(time.monotonic() - started), 60)
            errors.write(f"[{minutes:3d}:{rest:02d}] {text}\n")
            errors.flush()
        process = subprocess.Popen(command, cwd=conversion, text=True, bufsize=1,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=errors, start_new_session=True)

        def read():
            for line in process.stdout:
                inbox.put(line)
            inbox.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        code = 1
        try:
            while True:
                if usage.out_of_time():
                    result["status"] = "time_limit"
                    code = 124
                    break
                try:
                    line = inbox.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    code = process.wait()
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    errors.write(line)
                    continue
                trace.write(json.dumps({"elapsed": time.monotonic() - started,
                                        "direction": "received", "message": event}) + "\n")
                trace.flush()
                kind = event.get("type")
                if kind == "response":
                    message = event.get("message") or {}
                    if event.get("compaction"):
                        result["compactions"] = event["compaction"]
                        note(f"compacted context ({event.get('context_tokens')} tokens); notes: "
                             f"{' '.join((message.get('content') or '').split())[:300]}")
                        message = {}
                    if text := (message.get("content") or "").strip():
                        note(text)
                    for call in message.get("tool_calls") or []:
                        function = call.get("function", {})
                        note(f"> {function.get('name')}: "
                             f"{' '.join(str(function.get('arguments', '')).split())[:200]}")
                    for key, value in counts(event).items():
                        total[key] += value
                    timings = event.get("timings") or {}
                    seconds["prompt_seconds"] += timings.get("prompt_ms", 0) / 1000
                    seconds["generation_seconds"] += timings.get("predicted_ms", 0) / 1000
                    result["turns"] = event.get("turn")
                    result["served_model"] = event.get("model")
                    point = usage.update(total)
                    with (conversion / "tokens.jsonl").open("a") as tokens:
                        tokens.write(json.dumps({"elapsed": time.monotonic() - started, **point}) + "\n")
                    if usage.budget and point["weighted_tokens"] >= usage.budget:
                        result["status"] = "token_limit"
                        code = 124
                        break
                elif kind == "shrink":
                    result.setdefault("shrinks", []).append(event.get("dropped"))
                    note(f"made room for compaction notes by dropping {event.get('dropped')}"
                         + (f" ({event['detail'][:200]})" if event.get("detail") else ""))
                elif kind == "elide":
                    result.setdefault("elisions", []).append(
                        {key: event.get(key) for key in ("turn", "shortened", "context_estimate", "enough")})
                    note(f"shortened {event.get('shortened')} old tool outputs; context "
                         f"~{event.get('context_estimate')} tokens"
                         + ("" if event.get("enough") else "; writing notes as well"))
                elif kind == "nudge":
                    result["nudges"] = result.get("nudges", 0) + 1
                    note("asked to make one more improvement attempt before finishing")
                elif kind == "retry":
                    result["retries"] += 1
                    note(f"server unavailable ({event.get('reason')}); retry {event.get('attempt')} "
                         f"in {event.get('wait_seconds')} s")
                elif kind == "tool" and event.get("is_error"):
                    note("! " + " ".join(str(event.get("output", "")).split())[-300:])
                elif kind == "done":
                    result["status"] = event.get("status", "failed")
                    if event.get("detail"):
                        result["detail"] = event["detail"]
                        note(f"agent stopped: {result['status']}: {event['detail'][:500]}")
        except KeyboardInterrupt:
            result["status"] = "interrupted"
            raise
        finally:
            if process.poll() is None:
                stop_process(process)
            reader.join(timeout=5)
            process.stdout.close()
            if code == 0 and result["status"] != "completed":
                code = 1
            result.update(usage.snapshot())
            result.update({key: round(value, 3) for key, value in seconds.items()})
            result["elapsed_seconds"] = round(time.monotonic() - started, 3)
            (conversion / "run.json").write_text(json.dumps(result, indent=2) + "\n")
    return code, result
