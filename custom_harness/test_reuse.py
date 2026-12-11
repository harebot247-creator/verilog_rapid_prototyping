"""The harness's history must re-render to exactly the tokens the server generated.

llama-server caches the tokens it generated; the next request sends the parsed
message back (agent.resent) and the server renders it again with the chat
template. If that round trip is not an exact inverse (tool-call JSON spacing,
whitespace around reasoning, re-tokenization), every turn re-prefills from the
first differing token. cache_n is the server's token-by-token common prefix with
what the slot holds, so each follow-up request here must reuse all of

    held = prompt_n + cache_n + predicted_n (turn k)

except that the last sampled token (end of turn) is only in the cache when a
speculative draft batch happened to verify it; then held - 1 is reused, and the
next prompt's token at that position must be the end-of-turn token.

Needs a running llama-server with at most as many conversations as slots (one
at a time here): VRP_LLAMA_URL, default http://127.0.0.1:9948; skipped if none.

    python -m pytest -q custom_harness/test_reuse.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from custom_harness import agent  # noqa: E402
from custom_harness.run import load_settings  # noqa: E402

URL = os.environ.get("VRP_LLAMA_URL", "http://127.0.0.1:9948")


def _server_up() -> bool:
    try:
        with urllib.request.urlopen(URL + "/health", timeout=5) as reply:
            return reply.status == 200
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _server_up(), reason=f"no llama-server at {URL}")

SETTINGS = load_settings()
TOOLS = [agent.BASH, *agent.FILE_TOOLS]
KWARGS = ({"enable_thinking": True, "reasoning_effort": SETTINGS["reasoning_effort"]}
          if SETTINGS["thinking"] else {"enable_thinking": False})
TOOL_OUTPUT = 'tb_top.v\nrtl/dut.v\nMakefile\n  indented "quoted" {braces} ünïcode ✓\n'

CONVERSATIONS = {
    "tool_call": "Run `ls -la` with the bash tool, then tell me which file is the testbench.",
    "json_escapes": ("Use write_file to create the file 'notes/a b.txt' whose content is exactly these three "
                     "lines:\nline one\n\t\"quoted\" {braces} \\ backslash ünïcode ✓\nlast line\n"
                     "Then read it back with the bash tool."),
    "two_calls_at_once": "In one response, call the bash tool twice: once to run `date` and once to run `uname -a`.",
    "plain_text": "Without using any tool, explain in two sentences what a FIR filter is.",
}


def post(path: str, body: dict) -> dict:
    request = urllib.request.Request(URL + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=None) as reply:
        return json.load(reply)


def body(messages: list[dict]) -> dict:
    return {"messages": messages, "tools": TOOLS, "stream": False, "max_tokens": 2048,
            "temperature": 0, "chat_template_kwargs": KWARGS}


def tokens(messages: list[dict]) -> list[int]:
    """The prompt the server builds for these messages, as token ids."""
    prompt = post("/apply-template", body(messages))["prompt"]
    return post("/tokenize", {"content": prompt, "add_special": False, "parse_special": True})["tokens"]


END_OF_TURN = None


def end_of_turn() -> int:
    global END_OF_TURN
    if END_OF_TURN is None:
        END_OF_TURN, = post("/tokenize", {"content": "<|im_end|>", "add_special": False, "parse_special": True})["tokens"]
    return END_OF_TURN


@pytest.mark.parametrize("name", list(CONVERSATIONS))
def test_history_rerenders_to_the_generated_tokens(name: str) -> None:
    messages = [{"role": "system", "content": agent.SYSTEM.format(cwd="/work/project")},
                {"role": "user", "content": CONVERSATIONS[name]}]
    held = None  # tokens the previous turn left in the slot
    for turn in range(4):
        prompt = tokens(messages)
        reply = post("/v1/chat/completions", body(messages))
        timings = reply["timings"]
        assert len(prompt) == timings["prompt_n"] + timings["cache_n"], "apply-template/tokenize is not the server's prompt"
        if held is not None:
            reused = timings["cache_n"]
            assert reused in (held, held - 1), (
                f"turn {turn}: reused {reused} of the {held} tokens the slot held; the history re-rendered "
                f"differently from what the server generated (first difference near token {reused})")
            if reused == held - 1:
                assert prompt[reused] == end_of_turn(), f"turn {turn}: token {reused} is not the end-of-turn token"
        held = timings["prompt_n"] + timings["cache_n"] + timings["predicted_n"]
        message = reply["choices"][0]["message"]
        messages.append(agent.resent(message, SETTINGS["preserve_thinking"]))
        calls = message.get("tool_calls") or []
        for call in calls:
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": TOOL_OUTPUT})
        if not calls:
            messages.append({"role": "user", "content": "Now say the same thing in one sentence."})
    assert held is not None


def test_a_changed_reply_is_detected() -> None:
    """The check has teeth: one changed character in the resent reply stops reuse there
    (whitespace would not do: the template trims it)."""
    messages = [{"role": "system", "content": agent.SYSTEM.format(cwd="/work/project")},
                {"role": "user", "content": CONVERSATIONS["plain_text"]}]
    first = post("/v1/chat/completions", body(messages))
    t = first["timings"]
    held = t["prompt_n"] + t["cache_n"] + t["predicted_n"]
    changed = agent.resent(first["choices"][0]["message"], SETTINGS["preserve_thinking"])
    changed["content"] = "X" + (changed.get("content") or "")
    second = post("/v1/chat/completions", body([*messages, changed, {"role": "user", "content": "Again."}]))
    assert second["timings"]["cache_n"] < held - 1
