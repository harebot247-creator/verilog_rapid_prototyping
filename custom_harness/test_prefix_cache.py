"""prefix_cache.prepare with a fake llama-server. Run:
python3 -m pytest -q custom_harness/test_prefix_cache.py"""
import json
from pathlib import Path

import pytest

from custom_harness import prefix_cache


class FakeServer:
    """Characters are tokens; slots are dicts; saves go to slot_dir."""

    def __init__(self, slot_dir: Path, save_ok: bool = True):
        self.slot_dir, self.save_ok, self.slots, self.calls = slot_dir, save_ok, {}, []

    def __call__(self, upstream, path, body=None):
        self.calls.append(path.split("?")[0] + ("?" + path.split("?")[1] if "?" in path else ""))
        if path == "/apply-template":
            return {"prompt": "".join(m["content"] for m in body["messages"])}
        if path == "/tokenize":
            return {"tokens": [ord(c) for c in body["content"]]}
        if path == "/props":
            return {"model_path": "m.gguf"}
        if path == "/completion":
            self.slots[body["id_slot"]] = list(body["prompt"])
            return {}
        slot = int(path.split("/")[2].split("?")[0])
        if "action=save" in path:
            if not self.save_ok:
                import urllib.error
                raise urllib.error.HTTPError(path, 501, "no save path", {}, None)
            (self.slot_dir / body["filename"]).write_text(json.dumps(self.slots[slot]))
            return {"n_saved": len(self.slots[slot])}
        if "action=restore" in path:
            self.slots[slot] = json.loads((self.slot_dir / body["filename"]).read_text())
            return {"n_restored": len(self.slots[slot])}
        raise AssertionError(path)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(prefix_cache, "MIN_TOKENS", 10)
    slot_dir = tmp_path / "slots"
    slot_dir.mkdir()
    server = FakeServer(slot_dir)
    monkeypatch.setattr(prefix_cache, "call", server)

    def run(name: str, opt_in: bool = True) -> Path:
        folder = tmp_path / name
        folder.mkdir()
        if opt_in:
            (folder / prefix_cache.MARKER).write_text('{"harness": "x"}')
        return folder

    def body(folder: Path) -> dict:
        return {"messages": [{"role": "system", "content": "SHARED SYSTEM PROMPT. cwd: "},
                             {"role": "user", "content": f"{folder} do it"}]}
    return server, slot_dir, run, body


def test_build_once_then_restore(setup):
    server, slot_dir, run, body = setup
    first, second = run("a"), run("b")
    built = prefix_cache.prepare("u", slot_dir, first, 0, body(first))
    assert built["action"] == "built" and built["prefix_tokens"] == len("SHARED SYSTEM PROMPT. cwd: ")
    restored = prefix_cache.prepare("u", slot_dir, second, 1, body(second))
    assert restored["action"] == "restored" and server.slots[1] == server.slots[0]
    assert sum("action=save" in c for c in server.calls) == 1  # saved exactly once


def test_handled_once_per_run_and_opt_in_only(setup):
    server, slot_dir, run, body = setup
    folder, other = run("a"), run("plain", opt_in=False)
    assert prefix_cache.prepare("u", slot_dir, other, 0, body(other)) is None
    prefix_cache.prepare("u", slot_dir, folder, 0, body(folder))
    calls = len(server.calls)
    assert prefix_cache.prepare("u", slot_dir, folder, 0, body(folder)) is None
    assert len(server.calls) == calls  # a handled run is never touched again


def test_short_side_request_waits_for_the_real_one(setup):
    server, slot_dir, run, body = setup
    folder = run("a")
    side = {"messages": [{"role": "user", "content": f"x {folder}"}]}
    assert prefix_cache.prepare("u", slot_dir, folder, 0, side) is None
    assert "action" not in json.loads((folder / prefix_cache.MARKER).read_text())
    assert prefix_cache.prepare("u", slot_dir, folder, 0, body(folder))["action"] == "built"


def test_server_without_save_path(setup):
    server, slot_dir, run, body = setup
    server.save_ok = False
    folder = run("a")
    outcome = prefix_cache.prepare("u", slot_dir, folder, 0, body(folder))
    assert outcome["action"] == "unavailable" and "--slot-save-path" in outcome["error"]
    assert not list(slot_dir.glob("*.building"))


def test_responses_body_converted():
    chat = prefix_cache.as_chat({"instructions": "sys", "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
        "tools": [{"type": "function", "name": "f", "parameters": {}}]})
    assert chat["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert chat["tools"][0]["function"]["name"] == "f"
