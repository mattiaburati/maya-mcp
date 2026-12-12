"""Shared, per-user discovery of resident Maya bridge instances."""

import ctypes
import json
import os
from pathlib import Path
import tempfile

_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87


def registry_directory():
    return Path(tempfile.gettempdir()) / "maya-mcp-instances"


def register(instance):
    directory = registry_directory()
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{instance['pid']}.json"
    # NamedTemporaryFile is created owner-only (0600) on POSIX; the session is a secret.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False,
    ) as handle:
        temporary = Path(handle.name)
        json.dump(instance, handle)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def process_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # Exists, owned by another user.
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:  # Process no longer exists.
            return False
        if error == _ERROR_ACCESS_DENIED:
            # Exists but is protected or elevated; the session check rejects a reused PID.
            return True
        raise ctypes.WinError(error)
    try:
        status = kernel.WaitForSingleObject(handle, 0)
        if status not in (0, 258):  # WAIT_OBJECT_0 / WAIT_TIMEOUT
            raise ctypes.WinError(ctypes.get_last_error())
        return status == 258
    finally:
        kernel.CloseHandle(handle)


def _valid(instance, path):
    return (isinstance(instance, dict)
            and type(instance.get("pid")) is int and instance["pid"] > 0
            and path.stem == str(instance["pid"])
            and type(instance.get("port")) is int and 1024 <= instance["port"] <= 65535
            and isinstance(instance.get("session"), str) and instance["session"])


def discover(protocol=None, issues=None):
    """Return live registrations; problems are appended to issues instead of failing all."""
    issues = [] if issues is None else issues
    found = []
    for path in sorted(registry_directory().glob("*.json")):
        # A process can exit between enumeration and reading its registration.
        try:
            instance = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            issues.append(f"Unreadable registration {path.name}: {type(error).__name__}")
            continue
        if not _valid(instance, path):
            issues.append(f"Invalid registration {path.name}")
            continue
        try:
            alive = process_alive(instance["pid"])
        except OSError as error:
            issues.append(f"Cannot query Maya PID {instance['pid']}: {error}")
            continue
        if not alive:
            # Crashed processes never run atexit; drop their stale registration.
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if protocol is not None and instance.get("protocol") != protocol:
            issues.append(f"Maya PID {instance['pid']} bridge protocol "
                          f"{instance.get('protocol', 'unknown')} differs from server protocol "
                          f"{protocol}. Update and restart Maya and the MCP client.")
            continue
        found.append(instance)
    return found
