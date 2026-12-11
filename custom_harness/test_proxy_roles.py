"""proxy.single_system: system/developer messages only at the start, as Qwen's chat
template requires. Run: python3 -m pytest -q custom_harness/test_proxy_roles.py"""
import struct
from pathlib import Path

import pytest

from custom_harness.proxy import single_system

QWEN38 = Path("/srv/hf-cache/hub/models--SC117--Qwen3.8-Flash-Next-GSQ-RCO-abliterated-GGUF/snapshots/"
              "90a3350cd800ec1fe0d1660a38414ad9e985782f/IQ3_S/"
              "Qwen3.8-Flash-Next-GSQ-RCO-abliterated-IQ3_S-00001-of-00002.gguf")

# Roughly what llama-server builds from a Codex /v1/responses request.
CODEX = [{"role": "system", "content": "You are Codex"},
         {"role": "developer", "content": "<permissions>"},
         {"role": "user", "content": "<environment_context>"},
         {"role": "user", "content": "Implement"},
         {"role": "assistant", "content": "ok"},
         {"role": "developer", "content": "<model_switch>"}]


def test_leading_run_kept_later_demoted():
    out = single_system({"messages": CODEX})["messages"]
    assert [m["role"] for m in out] == ["system", "developer", "user", "user", "assistant", "user"]
    assert out[:5] == CODEX[:5]  # the cached prefix is untouched
    assert out[5]["content"] == "[developer message]\n<model_switch>"


def test_responses_parts():
    request = {"instructions": "x", "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "d"}]}]}
    out = single_system(request)["input"][1]
    assert out["role"] == "user"
    assert out["content"][0] == {"type": "input_text", "text": "[developer message]\n"}


def test_unchanged_request_is_same_object():
    request = {"messages": CODEX[:5]}
    assert single_system(request) is request


def chat_template(path: Path) -> str:
    with path.open("rb") as stream:
        assert stream.read(4) == b"GGUF"
        _, _, pairs = struct.unpack("<IQQ", stream.read(20))
        sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

        def text():
            return stream.read(struct.unpack("<Q", stream.read(8))[0]).decode()

        def value(kind):
            if kind == 8:
                return text()
            if kind == 9:
                inner, count = struct.unpack("<IQ", stream.read(12))
                return [value(inner) for _ in range(count)]
            return stream.read(sizes[kind])
        for _ in range(pairs):
            key = text()
            found = value(struct.unpack("<I", stream.read(4))[0])
            if key == "tokenizer.chat_template":
                return found
    raise LookupError("no chat template")


@pytest.mark.skipif(not QWEN38.exists(), reason="Qwen3.8 GGUF not present")
def test_qwen38_template_accepts_result():
    jinja2 = pytest.importorskip("jinja2")

    def fail(message):
        raise RuntimeError(message)
    environment = jinja2.Environment()
    environment.globals["raise_exception"] = fail
    template = environment.from_string(chat_template(QWEN38))
    with pytest.raises(RuntimeError, match="System message must be at the beginning"):
        template.render(messages=CODEX, add_generation_prompt=True)
    template.render(messages=single_system({"messages": CODEX})["messages"], add_generation_prompt=True)


def test_output_limit_added_only_when_missing():
    import json
    import model
    from custom_harness.proxy import DEFAULT_MAX_OUTPUT_TOKENS, pin
    assert DEFAULT_MAX_OUTPUT_TOKENS == model.MAX_OUTPUT_TOKENS
    codex = json.loads(pin(json.dumps({"input": [], "instructions": "x"}).encode(), 3))
    assert codex["max_output_tokens"] == DEFAULT_MAX_OUTPUT_TOKENS and codex["id_slot"] == 3
    custom = json.loads(pin(json.dumps({"messages": [], "max_tokens": 1234}).encode(), 3))
    assert custom["max_tokens"] == 1234 and "max_output_tokens" not in custom
