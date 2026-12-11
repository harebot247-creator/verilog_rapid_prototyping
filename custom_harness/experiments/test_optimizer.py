"""Tests for the optimizer's pieces that do not need Ax or a server:
python3 -m pytest custom_harness/experiments/test_optimizer.py"""
from __future__ import annotations

import json
import random
from pathlib import Path

import yaml

import variants
from custom_harness import proxy
from custom_harness.experiments import outcomes, space
from custom_harness.run import load_settings


def test_legacy_values_reproduce_the_old_harness():
    options, local = space.run_settings({p.name: p.legacy for p in space.PARAMETERS}, True, 32768)
    assert options["sentences"] == [] and local["compact_extra"] == [] and local["resume_extra"] == []
    for name, value in options.items():
        if name in variants.OPTIONS:
            assert value == variants.DEFAULTS[name], name
    defaults = load_settings()
    assert local["thinking"] is True and local["reasoning_effort"] == "medium"
    for name, value in local.items():
        if name in ("max_tokens_per_turn",):
            assert value is None
        elif name != "context_size":
            assert value == defaults[name], name


def test_initial_draws_round_trip_through_a_run_record():
    rng = random.Random(3)
    for _ in range(200):
        params = space.sample_initial(rng)
        options, local = space.run_settings(params, True, 32768)
        assert local["context_size"] == 32768
        back = space.from_run(options, local)
        assert back is not None
        for name, value in params.items():
            if name == "max_tokens_per_turn" and value >= 32768:
                assert back[name] == space.BY_NAME[name].bounds[1]
            elif name == "eval_vivado" and options["ip_blocks"] in ("allow", "encourage"):
                assert back[name] is True
            else:
                assert back[name] == value, name


def test_context_size_is_not_a_parameter():
    assert "context_size" not in space.BY_NAME
    assert "context_size" not in space.sample_initial(random.Random(5))


def test_removed_parameters_exclude_runs_that_used_other_values():
    assert space.from_run({}, {"temperature": 0.6}) is None
    assert space.from_run({}, {"budget_notice": True}) is None
    legacy = space.from_run({}, {"temperature": None})
    assert legacy["compaction_notes"] == "free" and legacy["act_early"] is False


def test_reasoning_maps_both_ways_and_drops_xhigh():
    params = {p.name: p.legacy for p in space.PARAMETERS}
    params["reasoning"] = "none"
    options, local = space.run_settings(params, True, 32768)
    assert local["thinking"] is False and space.from_run(options, local)["reasoning"] == "none"
    assert space.from_run({}, {"thinking": True, "reasoning_effort": "xhigh"}) is None
    assert space.from_run({}, {"thinking": True, "reasoning_effort": "low"})["reasoning"] == "low"


def test_projects_without_ip_drop_ip_targets():
    params = {p.name: p.legacy for p in space.PARAMETERS}
    params.update(targets="full_ip", objective="match_ip")
    options, _ = space.run_settings(params, False, 32768)
    assert options["targets"] == "none" and options["objective"] == "current"


def test_variant_sentences_load(tmp_path):
    path = tmp_path / "v.yaml"
    path.write_text(yaml.safe_dump({"sentences": ["Do A."], "ip_blocks": "allow", "stop": "two_more"}))
    options, local = variants.load(path)
    assert options["sentences"] == ["Do A."] and options["ip_blocks"] == "allow" and local == {}


def test_outcomes_from_records(tmp_path):
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "params.yaml").write_text("output: {bits: 16, frac: 0, signed: true}\n")
    rows = [{"tool": "sim", "exit": 0, "reference": "copied", "args": [], "precision_bits": 9.5},
            {"tool": "sim", "exit": 0, "reference": "original", "args": [], "exact": True},
            {"tool": "synth", "exit": 0, "reference": "original", "args": ["--implement"],
             "lut": 176, "lut_available": 17600, "ff": 352, "ff_available": 35200,
             "dsp": 8, "dsp_available": 80, "ram": 0, "ram_available": 60}]
    (tmp_path / "evald.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "llm_requests.jsonl").write_text(json.dumps(
        {"timings": {"prompt_n": 409, "cache_n": 0, "predicted_n": 64}}) + "\n")
    found = outcomes.measure(tmp_path, 64, {"decode_seconds_per_context_token": 0})
    assert found["accuracy_bits"] == 16 + outcomes.EXACT_BONUS
    assert abs(found["resource_pct"] - 12.0) < 1e-9
    # 409 prompt tokens = 1 s of prefill; on 64 slots, 64 tokens = one full decode step.
    assert abs(found["cost_prefill_seconds"] - 1.0) < 1e-9
    assert abs(found["cost_decode_seconds"] - 0.674) < 1e-9


def test_no_simulation_scores_zero_bits(tmp_path):
    found = outcomes.measure(tmp_path, 39)
    assert found["accuracy_bits"] == 0.0 and found["sim_valid"] is False


def test_proxy_only_logs_into_conversion_folders(tmp_path):
    (tmp_path / "conversion_x" / "r").mkdir(parents=True)
    assert proxy.run_folder("/run/conversion_x/r/-/v1/chat/completions", tmp_path) == \
        ((tmp_path / "conversion_x" / "r").resolve(), "/v1/chat/completions")
    assert proxy.run_folder("/run/conversion_x/../etc/-/v1/x", tmp_path) is None
    assert proxy.run_folder("/run/other/r/-/v1/x", tmp_path) is None
    assert proxy.run_folder("/v1/chat/completions", tmp_path) is None


def test_proxy_pins_a_run_to_its_slot():
    assert proxy.pinned_slot("/run/conversion_x/r/slot/5/-/v1/chat/completions") == \
        ("/run/conversion_x/r/-/v1/chat/completions", 5)
    assert proxy.pinned_slot("/run/conversion_x/r/-/v1/chat/completions") == \
        ("/run/conversion_x/r/-/v1/chat/completions", None)
    assert json.loads(proxy.pin(b'{"messages": [], "model": "local"}', 5)) == \
        {"messages": [], "model": "local", "id_slot": 5,
         "max_tokens": proxy.DEFAULT_MAX_OUTPUT_TOKENS}  # added because the request had none
    assert proxy.pin(b'{"content": "tokenize me"}', 5) == b'{"content": "tokenize me"}'
    assert proxy.pin(b"not json", 5) == b"not json"


def test_proxy_scans_anthropic_stream_usage():
    scan = proxy.Scan()
    scan.chunk(b'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}\n\n'
               b'data: {"type":"message_delta","usage":{"output_tokens":7}}\n\ndata: {"timi')
    scan.chunk(b'ngs":{"prompt_n":5,"cache_n":0,"predicted_n":7}}\n\n')
    scan.finish()
    assert scan.usage == {"input_tokens": 5, "output_tokens": 7}
    assert scan.timings["predicted_n"] == 7


def test_target_ip_is_refused_before_measuring(tmp_path):
    import shutil
    import evald
    root = Path(__file__).resolve().parents[2] / "Projects" / "vivado_match"
    conversion = tmp_path / "conv"
    shutil.copytree(root / "_ip" / "golden" / "accum_s16_out32" / "rtl", conversion / "rtl")
    recorder = evald.Recorder(root / "accum_s16_out32", conversion / "rtl")
    for reference in ("copied", "original"):
        reply = recorder.evaluate("sim", [], reference)
        assert reply["exit"] == 3 and "c_accum" in reply["output"] and reply["record"]["target_ip"]
    # Another project's core is allowed (it is only refused where it is the target).
    assert evald.target_ip_use(root / "fir_lp21_round16_inf", conversion / "rtl") is None


def test_ip_menu_never_offers_the_core_under_test():
    import evald
    root = Path(__file__).resolve().parents[2] / "Projects" / "vivado_match"
    for name in ("accum_s16_out32", "fir_lp21_round16_inf", "cmpy_16x16_full", "fastconv256"):
        menu = variants.ip_menu(root / name, examples=True)
        for core in evald.forbidden_cores(root / name):
            assert f"ip:{core}:" not in menu, (name, core)
        assert "/home" not in menu
    # A multi-core project lists its sub-cores first, configured from other projects.
    menu = variants.ip_menu(root / "fastconv256", examples=True).splitlines()
    assert "cmpy" in menu[1] and "xfft" in menu[3]


def test_launches_refuse_a_kvu_server(monkeypatch):
    import pytest
    from custom_harness.experiments import optimize
    o = optimize.Optimizer.__new__(optimize.Optimizer)
    o.config = {"server": {"upstream": "http://127.0.0.1:9"}}

    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"total_slots": 39, "default_generation_settings": {"n_ctx": 32768}}).encode()
    monkeypatch.setattr(optimize.urllib.request, "urlopen", lambda *a, **k: Reply())
    monkeypatch.setattr(optimize.llama_rate, "server_process", lambda url: (1, "llama-server -np 39 -c 1277952"))
    assert o.read_server() and (o.server_slots, o.slot_ctx) == (39, 32768)
    monkeypatch.setattr(optimize.llama_rate, "server_process", lambda url: (1, "llama-server -np 39 -kvu"))
    with pytest.raises(SystemExit):
        o.read_server()


def test_slot_claims_are_exclusive_and_end_with_the_run(tmp_path, monkeypatch):
    import subprocess
    import sys
    from custom_harness import slots
    monkeypatch.setattr(slots, "DIR", tmp_path)
    first = slots.claim(3)
    assert first[0] == 0
    # handed to a run, then closed by the launcher: the run alone holds slot 0
    run = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], pass_fds=(first[1],))
    import os
    os.close(first[1])
    second = slots.claim(3)
    assert second[0] == 1 and slots.busy(3) == [0, 1]
    os.close(second[1])
    assert slots.busy(3) == [0]
    run.kill()
    run.wait()
    assert slots.busy(3) == []  # the run's end released its slot
    # reservations: live processes only
    path = slots.reserve(4)
    assert slots.reserved() == 4 and slots.reserved(exclude_pid=os.getpid()) == 0
    (tmp_path / "reservations" / "999999999.json").write_text('{"slots": 7, "pid": 999999999}')
    assert slots.reserved() == 4
    slots.release(path)
    assert slots.reserved() == 0


def test_claude_requests_become_pinned_chat_completions():
    from custom_harness import anthropic_bridge as bridge
    request = {"model": "local", "max_tokens": 100, "stream": True,
               "system": [{"type": "text", "text": "A. "}, {"type": "text", "text": "B."}],
               "tools": [{"name": "Bash", "description": "run", "input_schema": {"type": "object"}}],
               "messages": [
                   {"role": "user", "content": [{"type": "text", "text": "hi"}]},
                   {"role": "assistant", "content": [
                       {"type": "thinking", "thinking": "hmm"},
                       {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"b": 1, "a": 2}}]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                 "content": [{"type": "text", "text": "ok"}]}]},
                   {"role": "system", "content": "late system text"}]}
    chat = bridge.request_to_chat(request, 7)
    assert chat["id_slot"] == 7 and chat["stream"] is False
    roles = [m["role"] for m in chat["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "user"]  # one system message, first
    assert chat["messages"][0]["content"] == "A. B."
    assert chat["messages"][2]["tool_calls"][0]["function"]["arguments"] == '{"a":2,"b":1}'
    assert chat["messages"][2]["reasoning_content"] == "hmm"
    assert chat["messages"][3] == {"role": "tool", "tool_call_id": "t1", "content": "ok"}
    reply = {"choices": [{"finish_reason": "tool_calls", "message": {
        "reasoning_content": "r", "content": "x",
        "tool_calls": [{"id": "c1", "function": {"name": "Bash", "arguments": '{"command": "ls"}'}}]}}],
        "timings": {"prompt_n": 10, "cache_n": 90, "predicted_n": 5},
        "usage": {"prompt_tokens": 100, "completion_tokens": 5}}
    message = bridge.chat_to_message(reply, "local")
    assert [b["type"] for b in message["content"]] == ["thinking", "text", "tool_use"]
    assert message["stop_reason"] == "tool_use" and message["content"][2]["input"] == {"command": "ls"}
    assert message["usage"] == {"cache_read_input_tokens": 90, "input_tokens": 10, "output_tokens": 5}
    events = [name for name, _ in bridge.stream_events(message)]
    assert events[0] == "message_start" and events[-2:] == ["message_delta", "message_stop"]
