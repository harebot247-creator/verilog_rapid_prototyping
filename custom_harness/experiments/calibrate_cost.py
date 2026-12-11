#!/usr/bin/env python3
"""Measure the cost-model constants in optimize.yaml (cost:) on the live server.

Run only when the server is free: it fills every slot for a few minutes.

    python3 custom_harness/experiments/calibrate_cost.py [--base-url http://127.0.0.1:9948/v1]

prefill_tokens_per_second          one long prompt, 1 output token
decode_step_seconds                SLOTS concurrent requests with short prompts:
                                   one decode step = SLOTS / aggregate tokens/s
decode_seconds_per_context_token   the same with long prompts; the extra time per
                                   generated token divided by the context length
"""
from __future__ import annotations

import argparse
import json
import random
import threading
import time
import urllib.request

WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike".split()


def text(tokens: int, seed: int) -> str:
    rng = random.Random(seed)
    return f"[{seed}] " + " ".join(rng.choice(WORDS) for _ in range(tokens))


def ask(url: str, prompt: str, max_tokens: int) -> dict:
    body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
            "temperature": 0, "chat_template_kwargs": {"enable_thinking": False},
            "ignore_eos": True}
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request) as reply:
        return json.load(reply)


def concurrent(url: str, slots: int, context: int, generate: int) -> float:
    """Aggregate decode tokens/s with every slot busy at this context length."""
    prompts = [text(context, 1000 * context + i) for i in range(slots)]
    for prompt in prompts:  # prefill first, so the timed pass is decode only
        ask(url, prompt, 1)
    results = []

    def one(prompt):
        reply = ask(url, prompt, generate)
        results.append(reply["timings"])

    threads = [threading.Thread(target=one, args=(p,)) for p in prompts]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seconds = time.monotonic() - started
    return sum(t["predicted_n"] for t in results) / seconds


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:9948/v1")
    parser.add_argument("--slots", type=int, default=64)
    parser.add_argument("--long-context", type=int, default=12000)
    parser.add_argument("--generate", type=int, default=200)
    args = parser.parse_args()
    url = args.base_url.rstrip("/") + "/chat/completions"
    timings = ask(url, text(8000, 7), 1)["timings"]
    prefill = timings["prompt_n"] / (timings["prompt_ms"] / 1000)
    short = concurrent(url, args.slots, 50, args.generate)
    long = concurrent(url, args.slots, args.long_context, args.generate)
    step = args.slots / short
    per_context = max(0.0, (1 / long - 1 / short) / args.long_context)
    print(f"prefill_tokens_per_second: {prefill:.0f}")
    print(f"decode_step_seconds: {step:.3f}            # {short:.1f} tok/s aggregate, {args.slots} slots, short prompts")
    print(f"decode_seconds_per_context_token: {per_context:.2e}  # {long:.1f} tok/s at {args.long_context} context")


if __name__ == "__main__":
    main()
