"""Machine-wide claims on llama-server slots, shared by every launcher.

Two launchers share one server: the optimizer (experiments/optimize.py, the
local harness) and the baseline script (experiments/baselines.py: Claude Code,
Qwen Code, Codex). Every run owns one slot for its whole life (the proxy sends
its requests with id_slot), so no two runs may ever get the same slot.

A claim is an flock on .llm_slots/<N>.lock. The launcher takes it, hands the
open descriptor to the run's process (subprocess pass_fds) and closes its own
copy, so the lock lives exactly as long as the run's convert.py: it is released
when the run ends however it ends (exit, crash, kill -9), and a restarted
launcher sees which slots are busy without any bookkeeping.

A reservation (.llm_slots/reservations/<pid>.json, {"slots": K}) is how the
baseline script keeps K slots for itself: the optimizer runs at most
total - (live reservations) at once and so leaves them free as its own runs
finish. A reservation of a process that no longer exists is ignored.

Standard library only: the baseline script runs on the system python.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / ".llm_slots"


def _lock_path(slot: int) -> Path:
    DIR.mkdir(exist_ok=True)
    return DIR / f"{slot}.lock"


def claim(total: int) -> tuple[int, int] | None:
    """(slot, descriptor) for the lowest free slot of 0..total-1, or None when
    all are held. Pass the descriptor to the run (pass_fds) and then close it."""
    for slot in range(total):
        fd = os.open(_lock_path(slot), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            continue
        os.set_inheritable(fd, True)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        return slot, fd
    return None


def busy(total: int) -> list[int]:
    """Slots of 0..total-1 that some run holds now."""
    held = []
    for slot in range(total):
        fd = os.open(_lock_path(slot), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held.append(slot)
        finally:
            os.close(fd)
    return held


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reserve(count: int) -> Path:
    """Reserve ``count`` slots for this process until release() or its exit."""
    folder = DIR / "reservations"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{os.getpid()}.json"
    path.write_text(json.dumps({"slots": int(count), "pid": os.getpid()}) + "\n")
    return path


def release(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def reserved(exclude_pid: int | None = None) -> int:
    """Slots reserved by live processes other than ``exclude_pid``."""
    folder = DIR / "reservations"
    total = 0
    for path in folder.glob("*.json") if folder.is_dir() else ():
        try:
            entry = json.loads(path.read_text())
            pid, count = int(entry["pid"]), int(entry["slots"])
        except (OSError, ValueError, KeyError):
            continue
        if pid == exclude_pid:
            continue
        if not _alive(pid):
            release(path)
            continue
        total += count
    return total
