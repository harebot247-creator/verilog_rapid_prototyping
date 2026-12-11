"""Agent harnesses: parsing -m, building each CLI's command, sandbox state and
credentials, and recording non-secret model settings.

-m is HARNESS or HARNESS:MODEL. qwen, claude and whale take the prompt on their
command line; codex runs as an app-server and gets the prompt over its protocol
(codex_run.py). local is this repository's own agent loop (custom_harness/)
talking to a llama-server chat endpoint (custom_harness/settings.yaml).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
HARNESSES = ("qwen", "codex", "claude", "whale", "local")

# Forwarded into an agent sandbox only when set; redacted from dry runs.
SECRET_ENV = ("DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# Model name the codex, claude and qwen harnesses send to a local server
# (--endpoint); llama-server serves one model and ignores it.
LOCAL_MODEL = "local"


def endpoint_model(args: argparse.Namespace) -> str:
    return args.model.partition(":")[2] or LOCAL_MODEL


def check(args: argparse.Namespace) -> str:
    """Validate the model options and return the harness name."""
    harness, separator, model = args.model.partition(":")
    if harness not in HARNESSES or (separator and not model):
        raise ValueError("-m must be qwen, codex, claude, whale, local, or HARNESS:MODEL")
    if args.qwen_model and (harness != "qwen" or separator):
        raise ValueError("--qwen-model requires -m qwen without a model suffix")
    if args.reasoning_effort is not None and harness not in ("codex", "claude"):
        raise ValueError("--reasoning-effort currently requires the Codex or Claude harness "
                         "(local: set thinking in custom_harness/settings.yaml)")
    if harness == "claude" and args.reasoning_effort in ("none", "minimal"):
        raise ValueError("Claude Code --effort accepts low, medium, high, xhigh or max")
    return harness


def command(args: argparse.Namespace, harness: str, prompt: str,
            session_id: str | None = None, resume: bool = False) -> list[str]:
    """The agent CLI invocation that runs inside the sandbox.

    Claude runs under ``session_id`` (``resume`` continues it); Codex gets its
    thread over the app-server protocol, and qwen and whale are not resumable.
    """
    if harness == "codex":
        return [args.codex, "app-server", *codex_endpoint_config(args)]
    if harness == "claude":
        return claude_command(args, prompt, session_id, resume)
    if harness == "local":
        return local_command(args, prompt)
    return {"qwen": qwen_command, "whale": whale_command}[harness](args, prompt)


def qwen_command(args: argparse.Namespace, prompt: str) -> list[str]:
    # --safe-mode, like Claude Code's: no context files, hooks, extensions, skills
    # or MCP servers, and so no managed auto-memory. Without it every turn also
    # sent a memory-selection request (reading the user's ~/.qwen/memories, which
    # hold notes about this very project) through the run's slot, which evicted
    # the conversation's cached prompt (2026-11-14).
    command = [args.qwen, "-p", prompt, "--approval-mode", "yolo", "--safe-mode",
               "--output-format", "text",
               "--include-directories", str(args.input.resolve()),
               "--include-directories", str(ROOT)]
    model = args.model.partition(":")[2] or args.qwen_model
    if getattr(args, "endpoint", None):
        # A local OpenAI-compatible server (the optimizer's logging proxy).
        command.extend(("--openai-base-url", args.endpoint.rstrip("/") + "/v1",
                        "--openai-api-key", "local"))
        model = endpoint_model(args)
    if model:
        command.extend(("--model", model))
    return command


def codex_endpoint_config(args: argparse.Namespace) -> list[str]:
    """-c overrides pointing Codex at a local Responses-API server. The context
    window is the only other setting: Codex compacts against it by itself
    (verified 2026-11-09: with model_context_window=50000 and no
    model_auto_compact_token_limit, it compacted at a 46.5k-token turn)."""
    if not getattr(args, "endpoint", None):
        return []
    base = args.endpoint.rstrip("/") + "/v1"
    config = ["-c", "model_provider=vrp_local",
              "-c", f'model_providers.vrp_local={{name="vrp_local", base_url="{base}", '
                    f'wire_api="responses", requires_openai_auth=false, '
                    # Codex drops a stream after 5 min without an event and retries it;
                    # a local prefill under load can take longer. ~24.8 days: no limit.
                    f'stream_idle_timeout_ms=2147483647}}']
    if getattr(args, "context_window", None):
        config += ["-c", f"model_context_window={args.context_window}"]
    return config


# Output tokens one request of an external harness (Claude Code, Qwen Code,
# Codex) may generate on the local server. Each otherwise asks for nearly the
# whole slot: Claude Code sent max_tokens 32000 into a 32768-token slot, which
# left it believing the window was full, so it compacted on every turn
# (conversion_baselines_000); Qwen Code asked for ~30k; Codex sends no limit at
# all. At ~1 tok/s per slot one 4-5k-token answer already takes 90 min. Codex
# has no setting for it, so the proxy adds this limit to requests that carry
# none (custom_harness/proxy.py DEFAULT_MAX_OUTPUT_TOKENS, keep the two equal).
MAX_OUTPUT_TOKENS = 8192

QWEN_SETTINGS = ".qwen_system_settings.json"


def qwen_settings(context_window: int) -> str:
    """Qwen Code system settings (QWEN_CODE_SYSTEM_SETTINGS_PATH) declaring the
    context window; Qwen compresses against it by itself (verified 2026-11-09:
    with 40000 it clamps its output requests to fit)."""
    # Its client timeouts are off too (0 disables each): by default it gives up on
    # a request after 120 s without response headers ("timeout"), 4 min without a
    # chunk or 15 min in all, and retries from scratch. At the server's chosen
    # parallelism a request's prefill alone can take longer (conversion_optimize_011:
    # qwen dropped requests at 30 s and 120 s, and one answer took 2.4 h), so its
    # retries could never finish. convert.py --time-limit is the wall-clock control.
    return json.dumps({"model": {"generationConfig": {
        "contextWindowSize": context_window, "timeout": 0,
        "streamIdleTimeoutMs": 0, "streamMaxLifetimeMs": 0,
        "samplingParams": {"max_tokens": MAX_OUTPUT_TOKENS}}}}) + "\n"


def local_command(args: argparse.Namespace, prompt: str) -> list[str]:
    from custom_harness.run import load_settings
    settings = load_settings(args.model.partition(":")[2], getattr(args, "local_overrides", {}))
    return ["python3", str(ROOT / "custom_harness" / "agent.py"),
            "--settings", json.dumps(settings), prompt]


def claude_command(args: argparse.Namespace, prompt: str, session_id: str | None = None,
                   resume: bool = False) -> list[str]:
    # --safe-mode drops the user's CLAUDE.md, skills, plugins, hooks and MCP
    # servers so runs depend only on the prompt; auth and built-in tools remain.
    # The session is persisted under its id so `convert.py --resume` can continue it.
    command = [args.claude, "-p", "--output-format", "stream-json", "--verbose",
               "--include-partial-messages",
               "--dangerously-skip-permissions", "--safe-mode"]
    if session_id:
        command.extend(("--resume" if resume else "--session-id", session_id))
    else:
        command.append("--no-session-persistence")
    model = args.model.partition(":")[2]
    if getattr(args, "endpoint", None):
        model = endpoint_model(args)
    if model:
        command.extend(("--model", model))
    if args.reasoning_effort is not None:
        command.extend(("--effort", args.reasoning_effort))
    return [*command, prompt]


def whale_command(args: argparse.Namespace, prompt: str) -> list[str]:
    command = [args.whale, "exec", "--dangerously-skip-permissions"]
    model = args.model.partition(":")[2]
    if model:
        command.extend(("--model", model))
    return [*command, prompt]


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser().resolve()


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")).expanduser().resolve()


def whale_home() -> Path:
    return Path(os.environ.get("WHALE_HOME", Path.home() / ".whale")).expanduser().resolve()


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def public_settings(value: object) -> object:
    """Keep configuration useful for comparisons without recording credentials."""
    if isinstance(value, dict):
        return {key: public_settings(item) for key, item in value.items()
                if isinstance(key, str) and not re.search(
                    r"key|token|secret|password|credential|authorization|auth", key,
                    re.IGNORECASE)}
    if isinstance(value, list):
        return [public_settings(item) for item in value]
    return value


def public_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    if port:
        host += f":{port}"
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def cli_version(executable: str) -> str | None:
    try:
        result = subprocess.run([executable, "--version"], capture_output=True,
                                text=True, timeout=5, check=True)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip().splitlines()[0] if result.stdout.strip() else None


def codex_catalog(executable: str) -> tuple[dict, str]:
    try:
        result = subprocess.run([executable, "debug", "models"], capture_output=True,
                                text=True, timeout=10, check=True)
        catalog = json.loads(result.stdout)
        if isinstance(catalog, dict) and isinstance(catalog.get("models"), list):
            return catalog, "codex debug models"
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
            ValueError):
        pass
    cached = read_json(codex_home() / "models_cache.json")
    return cached, "Codex models_cache.json" if cached else "unavailable"


def settings(args: argparse.Namespace) -> dict:
    """Snapshot non-secret model and harness settings for a batch experiment."""
    harness, _, requested = args.model.partition(":")
    info = {"model": requested or None, "harness": harness}
    if harness == "codex":
        config = read_toml(codex_home() / "config.toml")
        active_config = dict(config)
        profiles = config.get("profiles")
        profile = config.get("profile")
        if isinstance(profiles, dict) and isinstance(profile, str):
            selected_profile = profiles.get(profile)
            if isinstance(selected_profile, dict):
                active_config.update(selected_profile)
        catalog, source = codex_catalog(args.codex)
        models = [item for item in catalog.get("models", [])
                  if isinstance(item, dict) and isinstance(item.get("slug"), str)]
        selected = requested or active_config.get("model")
        if not selected:
            visible = [item for item in models if item.get("visibility") == "list"]
            selected = min(visible, key=lambda item: item.get("priority", 9999)).get("slug") if visible else None
        info["model"] = selected
        info["cli_version"] = cli_version(args.codex)
        info["catalog_source"] = source
        for key in ("model_reasoning_effort", "model_verbosity", "service_tier",
                    "model_provider", "profile"):
            if isinstance(active_config.get(key), (str, int, float, bool)):
                info[f"configured_{key}"] = active_config[key]
        entry = next((item for item in models if item["slug"] == selected), None)
        if entry:
            # These are prompt/onboarding text, not adjustable model settings.
            excluded = {"slug", "base_instructions", "model_messages",
                        "availability_nux"}
            info.update((key, value) for key, value in entry.items()
                        if key not in excluded)
    elif harness == "qwen":
        config = read_json(Path.home() / ".qwen" / "settings.json")
        configured = config.get("model")
        info["model"] = requested or args.qwen_model or (
            configured.get("name") if isinstance(configured, dict) else None)
        info["cli_version"] = cli_version(args.qwen)
        if isinstance(configured, dict):
            info["configured_model_settings"] = public_settings(configured)
    elif harness == "claude":
        config = read_json(claude_home() / "settings.json")
        info["model"] = requested or config.get("model") or os.environ.get("ANTHROPIC_MODEL")
        info["cli_version"] = cli_version(args.claude)
        for key in ("effortLevel", "alwaysThinkingEnabled"):
            if key in config:
                info[f"configured_{key}"] = config[key]
    elif harness == "local":
        from custom_harness.run import load_settings
        settings = load_settings(requested or "", getattr(args, "local_overrides", {}))
        info["model"] = settings["model"] or None
        info["api_base_url"] = public_url(settings["base_url"])
        info["local_settings"] = {key: value for key, value in settings.items()
                                  if key not in ("model", "base_url")}
    else:
        config = read_toml(whale_home() / "config.toml")
        info["model"] = requested or config.get("model") or "deepseek-v4-flash"
        info["cli_version"] = cli_version(args.whale)
        for key in ("reasoning_effort", "thinking_enabled"):
            if key in config:
                info[key] = config[key]
        providers = config.get("providers")
        provider = providers.get("deepseek", {}) if isinstance(providers, dict) else {}
        if isinstance(provider, dict):
            for key in ("api", "web_search"):
                if key in provider:
                    info[key] = provider[key]
        if os.environ.get("WHALE_API"):
            info["api"] = os.environ["WHALE_API"]
        endpoint = config.get("api")
        base_url = os.environ.get("DEEPSEEK_BASE_URL") or (
            endpoint.get("base_url") if isinstance(endpoint, dict) else None)
        if url := public_url(base_url):
            info["api_base_url"] = url
    info["requested_reasoning_effort"] = args.reasoning_effort
    if getattr(args, "endpoint", None):
        info["endpoint"] = public_url(args.endpoint)
        info["context_window"] = getattr(args, "context_window", None)
    info["codex_transport"] = "app-server" if harness == "codex" else None
    info["claude_transport"] = "print stream-json" if harness == "claude" else None
    return info


def complete_models(prefix: str) -> None:
    """Offer the visible models in Codex's /model catalog."""
    if prefix in ("", "qwen"):
        print("qwen")
    if "local".startswith(prefix):
        print("local")
    if "whale".startswith(prefix):
        print("whale")
    if "claude".startswith(prefix):
        print("claude")
    for alias in ("fable", "opus", "sonnet", "haiku"):
        if f"claude:{alias}".startswith(prefix) and prefix.startswith("claude"):
            print(f"claude:{alias}")
    if not prefix.startswith("codex:") and "codex:".startswith(prefix):
        print("codex:")
    if not prefix.startswith("codex:"):
        return
    try:
        result = subprocess.run(
            [os.environ.get("CODEX", "codex"), "debug", "models"],
            capture_output=True, text=True, timeout=5, check=True)
        catalog = json.loads(result.stdout)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
            ValueError):
        try:
            catalog = json.loads((codex_home() / "models_cache.json").read_text())
        except (OSError, ValueError):
            return
    for model in catalog.get("models", []):
        if isinstance(model, dict) and model.get("visibility") == "list":
            slug = model.get("slug")
            if isinstance(slug, str) and f"codex:{slug}".startswith(prefix):
                print(f"codex:{slug}")


def endpoint_env(harness: str, endpoint: str | None, context_window: int | None,
                 conversion: Path | None = None) -> list[str]:
    """bwrap --setenv arguments sending Claude Code to a local Anthropic-API
    server, or giving Qwen Code its context window. Only the window: each
    harness keeps its own compaction policy."""
    if harness == "qwen" and endpoint and context_window and conversion:
        return ["--setenv", "QWEN_CODE_SYSTEM_SETTINGS_PATH", str(conversion / QWEN_SETTINGS)]
    if harness != "claude" or not endpoint:
        return []
    env = {"ANTHROPIC_BASE_URL": endpoint.rstrip("/"), "ANTHROPIC_AUTH_TOKEN": "local",
           "ANTHROPIC_MODEL": LOCAL_MODEL, "ANTHROPIC_SMALL_FAST_MODEL": LOCAL_MODEL,
           "ANTHROPIC_DEFAULT_HAIKU_MODEL": LOCAL_MODEL,
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
           # Claude Code gives up on a request after 10 min by default and retries it;
           # a local prefill at full parallelism can take longer. ~24.8 days: no limit.
           "API_TIMEOUT_MS": "2147483647",
           # Its stream watchdog aborts a stream after 300 s (by default) without a
           # message event; the bridge's keep-alive pings do not count. That is what
           # dropped every long prefill at 765 s in conversion_baselines_000.
           "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "2147483647",
           "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT_TOKENS)}
    if context_window:
        # Documented for model IDs Claude Code does not recognise (ours is
        # "local"): the window it assumes and compacts against (verified
        # 2026-11-09: with 50000 it compacted at a 46k-token turn, without it never).
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(context_window)
    wrapped = []
    for name, value in env.items():
        wrapped.extend(("--setenv", name, value))
    return wrapped


def sandbox_binds(harness: str, endpoint: str | None = None,
                  context_window: int | None = None, conversion: Path | None = None) -> list[str]:
    """bwrap arguments giving one harness its state directory and credentials
    (and, with a local endpoint, the settings that point it there)."""
    home = Path.home()
    wrapped = []
    if harness == "qwen" and (home / ".qwen").exists():
        wrapped.extend(("--bind", str(home / ".qwen"), str(home / ".qwen")))
    if harness == "qwen":
        wrapped.extend(endpoint_env(harness, endpoint, context_window, conversion))
        # Qwen Code abandons a model request after 15 min (stream lifetime) or
        # 4 min without a chunk (idle) and retries it from scratch. A local
        # server prefilling several agents' contexts at once can legitimately
        # take longer, so the retries never finish. 0 disables both guards;
        # convert.py --time-limit is the wall-clock control. A value set in the
        # caller's environment (or generationConfig in settings.json) wins.
        # QWEN_CODE_API_TIMEOUT_MS is the request (response headers) timeout, 120 s by default.
        for name in ("QWEN_STREAM_MAX_LIFETIME_MS", "QWEN_STREAM_IDLE_TIMEOUT_MS", "QWEN_CODE_API_TIMEOUT_MS"):
            wrapped.extend(("--setenv", name, os.environ.get(name, "0")))
    if harness == "local":
        agent = ROOT / "custom_harness"
        wrapped.extend(("--ro-bind", str(agent), str(agent)))
    if harness == "codex":
        auth = codex_home()
        if not auth.is_dir():
            raise RuntimeError(f"Codex home does not exist: {auth}")
        wrapped.extend(("--bind", str(auth), str(auth)))
        wrapped.extend(("--setenv", "CODEX_HOME", str(auth)))
    if harness == "claude":
        state = claude_home()
        if not state.is_dir():
            raise RuntimeError(f"Claude Code home does not exist: {state}; run claude and log in first")
        wrapped.extend(("--bind", str(state), str(state)))
        if "CLAUDE_CONFIG_DIR" in os.environ:
            wrapped.extend(("--setenv", "CLAUDE_CONFIG_DIR", str(state)))
        elif (home / ".claude.json").is_file():
            # The global config (account, onboarding) lives beside the directory.
            wrapped.extend(("--bind", str(home / ".claude.json"), str(home / ".claude.json")))
        if endpoint:
            wrapped.extend(endpoint_env(harness, endpoint, context_window))
        else:
            for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
                if value := os.environ.get(name):
                    wrapped.extend(("--setenv", name, value))
    if harness == "whale":
        state = whale_home()
        if not state.is_dir():
            raise RuntimeError(f"Whale home does not exist: {state}; run whale setup first")
        wrapped.extend(("--bind", str(state), str(state)))
        wrapped.extend(("--setenv", "WHALE_HOME", str(state)))
        for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "WHALE_API"):
            if value := os.environ.get(name):
                wrapped.extend(("--setenv", name, value))

    return wrapped
