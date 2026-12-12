"""Local, short-lived review data shared by Maya and the MCP frontend."""

import json
import re
import secrets
import tempfile
import time
from pathlib import Path

KEY_PATTERN = r"[A-Za-z0-9_-]{1,48}"
_KINDS = {"guard", "job", "snapshot", "rig"}


def directory(kind, key):
    if kind not in _KINDS or not re.fullmatch(KEY_PATTERN, key):
        raise ValueError("Invalid artifact name")
    return Path(tempfile.gettempdir()) / f"maya-mcp-{kind}-{key}"


def create(kind, key):
    path = directory(kind, key)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError(f"{kind} {key!r} already exists. Use a fresh name.") from None
    return path


def write(path, data):
    """Readers polling a running job must never see half a JSON file."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(kind, data):
    key = secrets.token_hex(8)
    write(create(kind, key) / "data.json", data)
    return key


def load_json(kind, key):
    return read(directory(kind, key) / "data.json")


def cleanup(max_age, now):
    # Never recurse or follow a redirected job folder.
    for path in Path(tempfile.gettempdir()).glob("maya-mcp-*-*"):
        _, _, kind, key = path.name.split("-", 3)
        if kind not in _KINDS or not re.fullmatch(KEY_PATTERN, key):
            continue
        try:
            if path.resolve() != path.parent.resolve() / path.name or not path.is_dir():
                continue
            marker = "status.json" if kind == "job" else "data.json"
            if not (path / marker).is_file():
                continue
            files = list(path.iterdir())
            if any(now - item.stat().st_mtime <= max_age for item in [path, *files]):
                continue
            for item in files:
                if re.fullmatch(r"(status|data|request|manifest)\.(json|tmp)|\d+\.jpg|clip\.webm", item.name):
                    item.unlink()
            path.rmdir()
        except OSError:
            continue  # In use, already removed or contains unrelated files.


class Job:
    """The bridge owns status after dispatch. The frontend can read it while Maya is busy."""

    def __init__(self, folder):
        self.path = Path(folder) / "status.json"
        self.started = time.monotonic()

    def update(self, state, **fields):
        write(self.path, {"state": state, "seconds": round(time.monotonic() - self.started, 2),
                          **fields})

    def progress(self, done, total):
        if type(done) is not int or type(total) is not int or not 0 <= done <= total or total < 1:
            raise ValueError("Expected integer progress in [0, total] with total > 0")
        self.update("running", done=done, total=total)
