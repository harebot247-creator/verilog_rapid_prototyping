#!/usr/bin/env python3
"""Proof of concept: a disk checkpoint of a harness's shared prompt prefix.

    python3 custom_harness/experiments/prompt_cache_poc.py --server http://127.0.0.1:9960 \
        --slot 1 --save-dir <llama-server --slot-save-path> A.json B.json [A2.json B2.json ...]

Each pair is the first request body of one harness in two different run folders
(dumped by the proxy with VRP_PROXY_DUMP=1). For each pair it:

1. renders both through the server's chat template (/apply-template) and
   tokenizes them; the longest common token prefix is what every run of that
   harness shares (it ends where the run's own text, e.g. its folder, starts);
2. prefills exactly that prefix into a slot and saves the slot to disk
   (/slots/N?action=save). Ending the saved state exactly at the prefix matters
   for hybrid models (recurrent layers): their state cannot be rolled back to an
   earlier token, so a checkpoint taken anywhere else is unusable;
3. erases the slot, restores the file (action=restore) and sends request B,
   comparing the prompt tokens processed and the wall time with a cold B.

The server needs --slot-save-path; files land there. A Responses-API body
(Codex) is converted to chat-completions form the way llama-server does it.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path


def call(server: str, path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(server + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request) as reply:
        return json.load(reply)


def as_chat(body: dict) -> dict:
    """A /v1/chat/completions body: Responses-API requests are converted."""
    if "messages" in body:
        return body
    messages = [{"role": "system", "content": body["instructions"]}] if body.get("instructions") else []
    for item in body.get("input", []):
        if item.get("type", "message") == "message":
            content = item["content"]
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content)
            messages.append({"role": item["role"], "content": content})
    tools = [{"type": "function", "function": {key: tool[key] for key in
                                               ("name", "description", "parameters") if key in tool}}
             for tool in body.get("tools", []) if tool.get("type") == "function"]
    return {"messages": messages, **({"tools": tools} if tools else {})}


def tokens(server: str, body: dict) -> list[int]:
    prompt = call(server, "/apply-template", body)["prompt"]
    return call(server, "/tokenize", {"content": prompt, "add_special": False,
                                      "parse_special": True})["tokens"]


def complete(server: str, slot: int, prompt: list[int], n_predict: int) -> tuple[float, dict]:
    started = time.monotonic()
    reply = call(server, "/completion", {"prompt": prompt, "id_slot": slot, "n_predict": n_predict,
                                         "cache_prompt": True})
    return time.monotonic() - started, reply.get("timings") or {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default="http://127.0.0.1:9960")
    parser.add_argument("--slot", type=int, default=1)
    parser.add_argument("--save-dir", type=Path, required=True,
                        help="the server's --slot-save-path (to report file sizes)")
    parser.add_argument("pairs", nargs="+", type=Path)
    args = parser.parse_args()
    if len(args.pairs) % 2:
        parser.error("give request bodies in A B pairs")
    server, slot = args.server.rstrip("/"), args.slot
    for first, second in zip(args.pairs[::2], args.pairs[1::2]):
        a, b = (tokens(server, as_chat(json.loads(path.read_text()))) for path in (first, second))
        shared = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        name = f"prefix_{first.parent.parent.name}.bin"

        call(server, f"/slots/{slot}?action=erase", {})
        cold, cold_t = complete(server, slot, b, 1)

        call(server, f"/slots/{slot}?action=erase", {})
        build, _ = complete(server, slot, b[:shared], 0)
        started = time.monotonic()
        saved = call(server, f"/slots/{slot}?action=save", {"filename": name})
        save_s = time.monotonic() - started

        call(server, f"/slots/{slot}?action=erase", {})
        started = time.monotonic()
        restored = call(server, f"/slots/{slot}?action=restore", {"filename": name})
        restore_s = time.monotonic() - started
        warm, warm_t = complete(server, slot, b, 1)

        size = (args.save_dir / name).stat().st_size / 2 ** 20
        print(json.dumps({
            "pair": f"{first} {second}", "prompt_tokens": len(b), "shared_prefix_tokens": shared,
            "shared_fraction": round(shared / len(b), 3),
            "cold": {"seconds": round(cold, 2), "prompt_n": cold_t.get("prompt_n"),
                     "cache_n": cold_t.get("cache_n")},
            "checkpoint": {"build_seconds": round(build, 2), "save_seconds": round(save_s, 2),
                           "restore_seconds": round(restore_s, 2), "file_mib": round(size, 1),
                           "n_saved": saved.get("n_saved"), "n_restored": restored.get("n_restored")},
            "restored": {"seconds": round(warm + restore_s, 2), "prompt_n": warm_t.get("prompt_n"),
                         "cache_n": warm_t.get("cache_n")}}, indent=1))


if __name__ == "__main__":
    main()
