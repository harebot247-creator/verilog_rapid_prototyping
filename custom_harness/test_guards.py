"""agent.py's early-kill guards, against a fake server that scripts each answer:
cache_miss, runaway_output, request_lost (slot idle), a slot that stays full, a
request the server keeps rejecting, and a tool call cut off mid-arguments.

    python -m pytest -q custom_harness/test_guards.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from custom_harness.run import load_settings  # noqa: E402

CALL = {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "echo hi"}'}}


def answer(timings: dict, finish: str = "tool_calls", delay: float = 0, error: tuple | None = None,
           call: dict | None = None) -> dict:
    return {"timings": timings, "finish": finish, "delay": delay, "error": error, "call": call}


def serve(script: list[dict], processing: bool = True) -> ThreadingHTTPServer:
    """A chat endpoint giving the n-th request the n-th scripted answer (the last one
    repeats), and the proxy's /proxy/slot/N answering is_processing=processing."""
    count = [0]
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps({"id": 0, "is_processing": processing}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            count[0] += 1
            step = script[min(count[0], len(script)) - 1]
            time.sleep(step["delay"])
            if step["error"]:
                code, text = step["error"]
                data, status = json.dumps({"error": {"message": text}}).encode(), code
            else:
                calls = [step["call"]] if step["call"] else [CALL] if step["finish"] == "tool_calls" else []
                data = json.dumps({"choices": [{"finish_reason": step["finish"], "index": 0, "message": {
                    "role": "assistant", "content": "", "tool_calls": calls}}], "timings": step["timings"]}).encode()
                status = 200
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass  # the client gave up (request guard)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.bodies = bodies
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_agent(tmp_path: Path, script: list[dict], processing: bool = True, server_out: list | None = None,
              **overrides) -> dict:
    """The run's final "done" event. The base URL pins slot 0, as the optimizer's do."""
    server = serve(script, processing)
    if server_out is not None:
        server_out.append(server)
    settings = {**load_settings(), "base_url": f"http://127.0.0.1:{server.server_port}/run/x/slot/0/-/v1",
                "tools": "bash",
                "context_size": 65536, "compact_at": 0.9, **overrides}
    done = subprocess.run([sys.executable, str(ROOT / "custom_harness" / "agent.py"), "--settings",
                           json.dumps(settings), "convert the design"], cwd=tmp_path, capture_output=True,
                          text=True, timeout=120)
    server.shutdown()
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    return [e for e in events if e.get("type") == "done"][-1]


def test_cache_miss_after_ordinary_appends(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 20}),   # first request: nothing to reuse
        answer({"prompt_n": 60, "cache_n": 990, "predicted_n": 20}),   # reused all but 10: fine
        answer({"prompt_n": 1100, "cache_n": 10, "predicted_n": 20}),  # re-prefilled ~1040 tokens
    ])
    assert done["status"] == "cache_miss" and done["turn"] == 3, done
    assert done["reused"] == 10 and done["expected_at_least"] == 1050 - 16
    assert "preserve_thinking" in done["settings"]


def test_runaway_output_when_one_response_reaches_the_guard(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 300}),
        answer({"prompt_n": 50, "cache_n": 1300, "predicted_n": 6144}, finish="length"),
    ], max_tokens_per_turn=None)
    assert done["status"] == "runaway_output" and done["turn"] == 2, done


def test_a_cut_off_under_the_designs_own_smaller_cap_is_not_a_runaway(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 1024}, finish="length"),
        answer({"prompt_n": 60, "cache_n": 1020, "predicted_n": 20}, finish="stop"),
    ], max_tokens_per_turn=1024)
    assert done["status"] != "runaway_output", done


def test_request_lost_when_the_slot_is_idle_and_no_answer_comes(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 20}),
        answer({"prompt_n": 60, "cache_n": 1010, "predicted_n": 20}, delay=5),
    ], processing=False, guard_request_minutes=0.02)
    assert done["status"] == "request_lost" and done["turn"] == 2, done


def test_a_slow_request_on_a_working_slot_is_waited_for(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 20}),
        answer({"prompt_n": 60, "cache_n": 1010, "predicted_n": 20}, delay=3, finish="stop"),
    ], processing=True, guard_request_minutes=0.01)
    assert done["status"] == "completed", done


def test_a_request_rejected_the_same_way_every_time_ends_the_run(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 20}),
        answer({}, error=(500, "Failed to parse tool call arguments as JSON")),
    ])
    assert done["status"] == "server_error" and "rejected" in done["detail"], done


def test_a_call_cut_off_mid_arguments_does_not_poison_the_history(tmp_path):
    cut = {"id": "c2", "type": "function", "function": {"name": "write_file",
                                                        "arguments": '{"path": "rtl/top.sv", "content": "mod'}}
    servers = []
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 900}, finish="length", call=cut),
        answer({"prompt_n": 60, "cache_n": 1890, "predicted_n": 20}, finish="stop"),
    ], server_out=servers, max_tokens_per_turn=900)
    assert done["status"] == "completed", done
    resent = [m for m in servers[0].bodies[1]["messages"] if m.get("tool_calls")]
    assert resent[-1]["tool_calls"][0]["function"]["arguments"] == "{}"
    tool = [m for m in servers[0].bodies[1]["messages"] if m["role"] == "tool"][-1]
    assert "cut off" in tool["content"]


def test_a_slot_that_stays_full_ends_the_run(tmp_path):
    done = run_agent(tmp_path, [
        answer({"prompt_n": 1000, "cache_n": 0, "predicted_n": 20}),
        answer({}, error=(500, "Context size has been exceeded.")),
    ])
    assert done["status"] == "context_limit" and "outgrew" in done["detail"], done
