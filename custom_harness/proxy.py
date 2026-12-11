#!/usr/bin/env python3
"""Logging reverse proxy in front of llama-server.

Every harness the optimizer runs (this repository's custom harness, Codex,
Claude Code, Qwen Code) reaches the server through this proxy, so every run gets
the same per-request record, built from the server's own numbers whatever the
client: llm_requests.jsonl in the run's conversion folder, one line per request
with llama-server's ``timings`` (prompt_n, cache_n, predicted_n, ms, draft
counts) and the API's ``usage``. The cost measure (experiments/outcomes.py)
reads only this file, so it is computed the same way for every harness.

A run's base URL names its folder:

    http://127.0.0.1:PORT/run/<folder relative to the repository>[/slot/<N>]/-/<upstream path>

With /slot/<N>, every generation request is sent with id_slot N (see pinned_slot).

e.g. .../run/conversion_optimize_000/runs/0007_fir8/-/v1/chat/completions. The
folder must exist under a conversion_* directory of the repository, or the
request is refused. The proxy keeps no state, so restarting it never loses a
run's place; runs retry while it is down.

Streams (server-sent events) pass through chunk by chunk and are scanned for
``timings``/``usage`` on the way. Standard library only.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

try:
    from custom_harness import anthropic_bridge, prefix_cache
except ImportError:  # run as a script from custom_harness/
    import anthropic_bridge
    import prefix_cache

ROOT = Path(__file__).resolve().parent.parent
RECORD = "llm_requests.jsonl"
SEPARATOR = "/-/"
HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer",
       "upgrade", "content-length", "host", "accept-encoding"}
_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def pinned_slot(path: str) -> tuple[str, int | None]:
    """'/run/<folder>/slot/<N>/-/<rest>' -> ('/run/<folder>/-/<rest>', N); other paths unchanged.
    A run owns llama-server slot N for its whole life: every generation request it
    makes is sent with id_slot N, so no other run's request ever lands in that
    slot and evicts its cached conversation."""
    head, separator, rest = path.partition(SEPARATOR)
    owner, marker, number = head.rpartition("/slot/")
    if separator and marker and number.isdigit():
        return owner + separator + rest, int(number)
    return path, None


SYSTEM_ROLES = ("system", "developer")
# The output limit given to a pinned request that names none (model.MAX_OUTPUT_TOKENS).
DEFAULT_MAX_OUTPUT_TOKENS = 8192
LIMIT_FIELDS = {"max_tokens", "max_completion_tokens", "max_output_tokens", "n_predict"}


def demote(item: dict, text_type: str) -> dict:
    """A system/developer message as a user message that says what it was."""
    note = f"[{item['role']} message]\n"
    content = item.get("content")
    if isinstance(content, str):
        content = note + content
    elif isinstance(content, list):
        content = [{"type": text_type, "text": note}, *content]
    return {**item, "role": "user", "content": content}


def single_system(request: dict) -> dict:
    """The request with system/developer messages only at the very start.

    Qwen's chat template merges a leading run of system/developer messages into
    one system block, and raises 'System message must be at the beginning'
    (HTTP 500) for any that comes later. Codex sends developer messages
    mid-conversation, so every one of its requests failed. Each later one is
    turned into a user message instead of being merged into the leading block:
    merging would rewrite the start of the prompt each time one arrives and
    discard the server's whole prompt cache, while a user message only adds
    tokens where it appears. (Responses API: llama-server puts `instructions`
    first as a system message, which leaves the leading run unbroken.)"""
    if isinstance(request.get("messages"), list):  # chat completions
        messages, text_type = request["messages"], "text"
    elif isinstance(request.get("input"), list):  # responses
        messages, text_type = request["input"], "input_text"
    else:
        return request
    changed, out, leading = False, [], True
    for item in messages:
        system = isinstance(item, dict) and item.get("role") in SYSTEM_ROLES
        leading = leading and system
        if system and not leading:
            item, changed = demote(item, text_type), True
        out.append(item)
    if not changed:
        return request
    return {**request, "messages" if "messages" in request else "input": out}


def pin(body: bytes, slot: int) -> bytes:
    """Add id_slot to a generation request (chat, completion, responses), with its
    system messages made acceptable to the chat template (single_system). Anthropic
    /v1/messages (Claude Code) never gets here: llama-server's conversion drops
    id_slot, so the proxy bridges it to chat completions (bridge_messages)."""
    try:
        request = json.loads(body)
    except ValueError:
        return body
    if not isinstance(request, dict) or not {"messages", "prompt", "input"} & request.keys():
        return body
    request = single_system(request)
    if not LIMIT_FIELDS & request.keys():
        # Codex sends no output limit and has no setting for one; without it the
        # server may generate until the slot is full (model.MAX_OUTPUT_TOKENS).
        request["max_output_tokens" if "input" in request else "max_tokens"] = DEFAULT_MAX_OUTPUT_TOKENS
    return json.dumps({**request, "id_slot": slot}).encode()


def run_folder(path: str, root: Path) -> tuple[Path, str] | None:
    """'/run/<folder>/-/<rest>' -> (folder, '/<rest>'), or None if not a valid run."""
    if not path.startswith("/run/") or SEPARATOR not in path:
        return None
    folder, rest = path[len("/run/"):].split(SEPARATOR, 1)
    parts = folder.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts) \
            or not parts[0].startswith("conversion_"):
        return None
    target = (root / folder).resolve()
    if root.resolve() not in target.parents or not target.is_dir():
        return None
    return target, "/" + rest


def find(value, key: str):
    """The last dict stored under ``key`` anywhere inside value."""
    found = None
    if isinstance(value, dict):
        for name, item in value.items():
            if name == key and isinstance(item, dict):
                found = item
            else:
                deeper = find(item, key)
                if deeper is not None:
                    found = deeper
    elif isinstance(value, list):
        for item in value:
            deeper = find(item, key)
            if deeper is not None:
                found = deeper
    return found


class Scan:
    """Collects timings and usage from a JSON body or an event stream."""

    def __init__(self):
        self.timings, self.usage, self.pending = None, {}, b""

    def json(self, value) -> None:
        timings = find(value, "timings")
        if timings and "prompt_n" in timings:
            self.timings = timings
        usage = find(value, "usage")
        if usage:
            # Anthropic streams split usage across events; keep the union.
            self.usage.update({key: item for key, item in usage.items() if item is not None})

    def chunk(self, data: bytes) -> None:
        self.pending += data
        *lines, self.pending = self.pending.split(b"\n")
        for line in lines:
            self.line(line)

    def line(self, line: bytes) -> None:
        line = line.strip()
        if line.startswith(b"data:"):
            payload = line[5:].strip()
            if payload and payload != b"[DONE]":
                try:
                    self.json(json.loads(payload))
                except ValueError:
                    pass

    def finish(self) -> None:
        if self.pending:
            self.line(self.pending)
            self.pending = b""


def record(folder: Path, entry: dict) -> None:
    path = folder / RECORD
    with _locks_guard:
        lock = _locks.setdefault(path, threading.Lock())
    with lock, path.open("a") as stream:
        stream.write(json.dumps(entry) + "\n")


# VRP_PROXY_DUMP=1: also write every generation request body, as sent upstream,
# to <run folder>/requests/NNNN.json (for prompt-prefix and cache experiments).
DUMP = os.environ.get("VRP_PROXY_DUMP") == "1"


def dump(folder: Path, body: bytes) -> None:
    if not DUMP:
        return
    target = folder / "requests"
    target.mkdir(exist_ok=True)
    (target / f"{len(list(target.iterdir())):04d}.json").write_bytes(body)


def request_summary(body: bytes) -> dict:
    """Small, non-content fields of a request body."""
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    keep = ("model", "max_tokens", "max_output_tokens", "stream", "temperature",
            "chat_template_kwargs", "reasoning", "thinking", "tool_choice")
    summary = {key: value[key] for key in keep if key in value}
    for key in ("messages", "input"):
        if isinstance(value.get(key), list):
            summary[f"n_{key}"] = len(value[key])
    if isinstance(value.get("tools"), list):
        summary["n_tools"] = len(value["tools"])
    return summary


def slot_state(upstream: str, number: str) -> tuple[int, dict]:
    """(status, payload) for GET /proxy/slot/<N>: whether llama-server is working on
    slot N (prefilling or generating), from its /slots (server flag --slots). Used by
    the custom harness's request guard; not logged, since it is not a model request."""
    if not number.isdigit():
        return 404, {"error": {"message": "/proxy/slot/<N>"}}
    try:
        connection = http.client.HTTPConnection(urlsplit(upstream).hostname, urlsplit(upstream).port or 80,
                                                timeout=30)
        connection.request("GET", "/slots")
        response = connection.getresponse()
        slots = json.loads(response.read())
    except (OSError, ValueError) as error:
        return 502, {"error": {"message": f"upstream /slots: {error}"}}
    if response.status != 200 or not isinstance(slots, list):
        return 502, {"error": {"message": f"upstream /slots answered {response.status}"}}
    for slot in slots:
        if isinstance(slot, dict) and slot.get("id") == int(number):
            return 200, {"id": slot["id"], "is_processing": slot.get("is_processing")}
    return 404, {"error": {"message": f"no slot {number}"}}


def make_handler(upstream: str, root: Path, slot_dir: Path | None = None):
    target = urlsplit(upstream)
    slot_dir = slot_dir or ROOT / ".llm_slots"

    def prefix(folder: Path, slot: int, request) -> dict | None:
        """Restore or build an opted-in run's prompt-prefix checkpoint (prefix_cache)."""
        if not isinstance(request, dict) or not {"messages", "input"} & request.keys():
            return None
        return prefix_cache.prepare(upstream, slot_dir, folder, slot, request)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def body(self) -> bytes:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                data = b""
                while True:
                    size = int(self.rfile.readline().strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        return data
                    data += self.rfile.read(size)
                    self.rfile.readline()
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def reply(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self) -> None:
            if self.path == "/proxy/health":
                return self.reply(200, {"upstream": upstream, "root": str(root), "slot_state": True,
                                        "prefix_cache": str(slot_dir)})
            if self.path.startswith("/proxy/slot/"):
                return self.reply(*slot_state(upstream, self.path.rsplit("/", 1)[1]))
            path, slot = pinned_slot(urlsplit(self.path).path)
            located = run_folder(path, root)
            if located is None:
                self.body()
                return self.reply(404, {"error": {"message": "not a run URL: "
                                                  "/run/<conversion folder>/-/<path>"}})
            folder, rest = located
            query = urlsplit(self.path).query
            body = self.body()
            if slot is not None and self.command == "POST" and rest.rstrip("/").endswith("/v1/messages"):
                return self.bridge_messages(folder, rest, body, slot)
            cache = None
            if slot is not None and self.command == "POST" and body:
                body = pin(body, slot)
                dump(folder, body)
                try:
                    cache = prefix(folder, slot, json.loads(body))
                except ValueError:
                    pass
            started, wall = time.monotonic(), time.time()
            entry = {"t_start": round(wall, 3), "method": self.command, "path": rest,
                     "request_bytes": len(body), "request": request_summary(body)}
            if cache:
                entry["prefix_cache"] = cache
            headers = {key: value for key, value in self.headers.items() if key.lower() not in HOP}
            headers["Content-Length"] = str(len(body))
            connection = http.client.HTTPConnection(target.hostname, target.port or 80)
            scan, sent = Scan(), 0
            # A client that hangs up (its run was stopped) must cancel the
            # server's work: llama-server stops a request when its connection
            # closes, so close ours as soon as the client's closes.
            done = threading.Event()
            watcher = threading.Thread(target=self.watch_client, args=(connection, done, entry),
                                       daemon=True)
            try:
                connection.request(self.command, rest + (f"?{query}" if query else ""),
                                   body=body if body or self.command in ("POST", "PUT") else None,
                                   headers=headers)
                watcher.start()
                response = connection.getresponse()
                entry["status"] = response.status
                streaming = (response.getheader("Content-Length") is None
                             or "event-stream" in (response.getheader("Content-Type") or ""))
                entry["stream"] = streaming
                self.send_response(response.status)
                for key, value in response.getheaders():
                    if key.lower() not in HOP:
                        self.send_header(key, value)
                if streaming:
                    # Close-delimited: no length, no chunked re-encoding.
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    self.end_headers()
                    while True:
                        data = response.read1(65536)
                        if not data:
                            break
                        scan.chunk(data)
                        sent += len(data)
                        self.wfile.write(data)
                        self.wfile.flush()
                    scan.finish()
                else:
                    data = response.read()
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    sent = len(data)
                    try:
                        scan.json(json.loads(data))
                    except ValueError:
                        if response.status >= 400:
                            entry["error"] = data[:500].decode(errors="replace")
                    if response.status >= 400 and "error" not in entry:
                        entry["error"] = data[:500].decode(errors="replace")
            except (BrokenPipeError, ConnectionResetError):
                entry["client_disconnected"] = True
            except OSError as error:
                entry["upstream_error"] = f"{type(error).__name__}: {error}"
                try:
                    self.reply(502, {"error": {"message": f"proxy: upstream unreachable: {error}"}})
                except OSError:
                    pass
            finally:
                done.set()
                connection.close()
                entry["seconds"] = round(time.monotonic() - started, 3)
                entry["response_bytes"] = sent
                entry["timings"] = scan.timings
                entry["usage"] = scan.usage or None
                record(folder, entry)

        def bridge_messages(self, folder: Path, rest: str, body: bytes, slot: int) -> None:
            """A pinned run's Anthropic /v1/messages request (Claude Code), sent as a
            chat completion with id_slot (see anthropic_bridge). A streaming client
            gets ping events while the server works, then the whole answer as events."""
            started, wall = time.monotonic(), time.time()
            entry = {"t_start": round(wall, 3), "method": "POST", "path": rest,
                     "bridged_to": "/v1/chat/completions", "request_bytes": len(body),
                     "request": request_summary(body)}
            try:
                request = json.loads(body)
                chat = single_system(anthropic_bridge.request_to_chat(request, slot))
            except (ValueError, AttributeError, TypeError) as error:
                entry.update(status=400, seconds=0.0)
                record(folder, entry)
                return self.reply(400, anthropic_bridge.error_body(400, f"proxy: bad request: {error}"))
            streaming = bool(request.get("stream"))
            entry["stream"] = streaming
            payload = json.dumps(chat).encode()
            dump(folder, payload)
            connection = http.client.HTTPConnection(target.hostname, target.port or 80)
            outcome: dict = {}
            # Run in call(), after the client has its response headers and pings:
            # building a checkpoint is a prefill, which must not trip Claude Code's
            # first-byte timeout.
            prepare = lambda: prefix(folder, slot, chat)  # noqa: E731

            def call():
                try:
                    outcome["prefix"] = prepare()
                    connection.request("POST", rest.rsplit("/v1/messages", 1)[0] + "/v1/chat/completions",
                                       body=payload, headers={"Content-Type": "application/json",
                                                              "Content-Length": str(len(payload))})
                    response = connection.getresponse()
                    outcome["status"], outcome["data"] = response.status, response.read()
                except OSError as error:
                    outcome["error"] = error
            worker = threading.Thread(target=call, daemon=True)
            done = threading.Event()
            watcher = threading.Thread(target=self.watch_client, args=(connection, done, entry), daemon=True)
            sent = 0
            try:
                worker.start()
                if streaming:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    self.end_headers()
                    while worker.is_alive():  # keep the client's connection alive while the server works
                        worker.join(15)
                        if worker.is_alive():
                            ping = anthropic_bridge.sse("ping", {"type": "ping"})
                            self.wfile.write(ping)
                            self.wfile.flush()
                            sent += len(ping)
                else:
                    watcher.start()
                    worker.join()
                if "error" in outcome:
                    raise outcome["error"]
                status, data = outcome["status"], outcome["data"]
                entry["status"] = status
                reply = None
                try:
                    reply = json.loads(data)
                except ValueError:
                    pass
                if status == 200 and isinstance(reply, dict):
                    entry["timings"] = reply.get("timings")
                    entry["usage"] = reply.get("usage")
                    message = anthropic_bridge.chat_to_message(reply, request.get("model"))
                    if streaming:
                        out = b"".join(anthropic_bridge.sse(e, d) for e, d in anthropic_bridge.stream_events(message))
                        self.wfile.write(out)
                        self.wfile.flush()
                        sent += len(out)
                    else:
                        out = json.dumps(message).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        sent += len(out)
                else:
                    text = data.decode(errors="replace")
                    entry["error"] = text[:500]
                    error = anthropic_bridge.error_body(status, text)
                    if streaming:
                        out = anthropic_bridge.sse("error", error)
                        self.wfile.write(out)
                        sent += len(out)
                    else:
                        out = json.dumps(error).encode()
                        self.send_response(status if status >= 400 else 502)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        sent += len(out)
            except (BrokenPipeError, ConnectionResetError):
                entry["client_disconnected"] = True
                if connection.sock is not None:  # cancel the server's work for a client that left
                    try:
                        connection.sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            except OSError as error:
                entry["upstream_error"] = f"{type(error).__name__}: {error}"
                if not streaming:
                    try:
                        self.reply(502, anthropic_bridge.error_body(502, f"proxy: upstream unreachable: {error}"))
                    except OSError:
                        pass
            finally:
                done.set()
                connection.close()
                entry["seconds"] = round(time.monotonic() - started, 3)
                entry["response_bytes"] = sent
                if outcome.get("prefix"):
                    entry["prefix_cache"] = outcome["prefix"]
                record(folder, entry)

        def watch_client(self, connection, done: threading.Event, entry: dict) -> None:
            """Close the upstream connection once the client's socket closes."""
            client = self.connection
            while not done.is_set():
                try:
                    readable, _, _ = select.select([client], [], [], 1.0)
                    if readable and not client.recv(1, socket.MSG_PEEK):
                        entry["client_disconnected"] = True
                        if connection.sock is not None:
                            connection.sock.shutdown(socket.SHUT_RDWR)
                        return
                except (OSError, ValueError):
                    return

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_any

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=9950)
    parser.add_argument("--upstream", default="http://127.0.0.1:9948")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--slot-dir", type=Path, default=ROOT / ".llm_slots",
                        help="llama-server's --slot-save-path, for prompt-prefix checkpoints (prefix_cache.py)")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.upstream, args.root, args.slot_dir.resolve()))
    server.daemon_threads = True
    print(f"proxy on 127.0.0.1:{args.port} -> {args.upstream}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
