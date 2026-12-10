"""Resident, standard-library-only bridge. Call start() inside Maya once."""

import contextlib
import atexit
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import threading
import time
import tokenize
import traceback

import maya_mcp_instances as instances

PROTOCOL_VERSION = 3
MAX_MESSAGE = 16 * 1048576
READ_TIMEOUT = 10.0
INLINE_LIMIT = 12000
STDOUT_LIMIT = 2000
REPR_LIMIT = 2000
OUTPUT_PREFIXES = ("maya-mcp-result-", "maya-mcp-stdout-")
OUTPUT_MAX_AGE = 24 * 3600
CLEANUP_INTERVAL = 3600
# Preserve the running endpoint across importlib.reload; the listener thread
# looks functions up through this module's globals, so it picks up new code.
_instance = globals().get("_instance")
_server = globals().get("_server")
_last_cleanup = globals().get("_last_cleanup", 0.0)


def start(port=None, security_warning=None):
    """Listen on a dedicated, token-authenticated loopback socket for this Maya process.

    security_warning is accepted for compatibility with existing userSetup.py
    calls. Maya's Command Port prompt no longer applies: every request must carry
    the per-session secret stored in the user's instance registry.
    """
    import maya.cmds as cmds

    if cmds.about(batch=True):
        raise RuntimeError("Start the bridge in Maya GUI, not mayapy/batch mode")
    global _instance, _server
    if _instance is not None:
        raise RuntimeError("Bridge already started; call stop() explicitly before restarting")
    if security_warning is not None and type(security_warning) is not bool:
        raise TypeError("security_warning must be a boolean")
    if port is not None and (type(port) is not int or not 1024 <= port <= 65535):
        raise ValueError("port must be an integer between 1024 and 65535")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port or 0))
        listener.listen(8)
        listener.settimeout(0.5)
        instance = {
            "pid": os.getpid(), "port": listener.getsockname()[1],
            "session": secrets.token_urlsafe(32), "protocol": PROTOCOL_VERSION,
        }
        instances.register(instance)
    except BaseException:
        listener.close()
        raise
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_serve, args=(listener, stop_event), name="maya-mcp-bridge", daemon=True,
    )
    _instance = instance
    _server = {"listener": listener, "thread": thread, "stop": stop_event}
    thread.start()
    atexit.register(_remove_registration, instance["pid"])
    _cleanup_outputs()
    return f"127.0.0.1:{instance['port']}"


def _remove_registration(pid):
    (instances.registry_directory() / f"{pid}.json").unlink(missing_ok=True)


def stop():
    """Close only the bridge-owned listener, leaving other integrations untouched."""
    global _instance, _server
    if _instance is None:
        raise RuntimeError("Bridge is not started")
    _remove_registration(_instance["pid"])
    if _server is None:
        # Started by protocol 2 (Command Port) before an importlib.reload.
        import maya.cmds as cmds

        name = f"127.0.0.1:{_instance['port']}"
        if cmds.commandPort(name, query=True):
            cmds.commandPort(name=name, close=True)
    else:
        _server["stop"].set()
        # A request waiting for the main thread cannot finish while stop() holds it.
        if _server["thread"] is not threading.current_thread():
            _server["thread"].join(timeout=2)
    _instance = None
    _server = None


def _serve(listener, stop_event):
    with listener:
        while not stop_event.is_set():
            try:
                connection, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with connection:
                try:
                    _handle_connection(connection)
                except Exception:
                    pass  # The client disconnected or timed out; nothing was left half-sent to Maya.


def _handle_connection(connection):
    connection.settimeout(READ_TIMEOUT)
    data = bytearray()
    while b"\n" not in data:
        chunk = connection.recv(65536)
        if not chunk:
            return
        data.extend(chunk)
        if len(data) > MAX_MESSAGE:
            connection.sendall(_error_reply("Request exceeds the bridge limit; no script was executed"))
            return
    line = bytes(data.split(b"\n", 1)[0])
    rejection = _authenticate(line)
    if rejection is not None:
        reply = rejection
    else:
        reply = _run_on_main(dispatch, line.decode("utf-8"))
    connection.sendall(reply.encode("utf-8") + b"\n")


def _authenticate(line):
    """Reject anything that is not a current-protocol request with this session's secret."""
    try:
        request = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        request = None
    session = request.get("session") if isinstance(request, dict) else None
    current = _instance
    if (current is None or not isinstance(session, str)
            or not hmac.compare_digest(session.encode("utf-8"), current["session"].encode("utf-8"))):
        return _error_reply("Unauthenticated request rejected; no script was executed").decode("ascii")
    if request.get("version") != PROTOCOL_VERSION:
        return _error_reply("Bridge protocol mismatch; reload the Maya bridge").decode("ascii")
    return None


def _error_reply(message):
    return json.dumps({"ok": False, "error": message}, separators=(",", ":")).encode("ascii")


def _run_on_main(function, *args):
    import maya.utils

    return maya.utils.executeInMainThreadWithResult(function, *args)


def _require_main_thread():
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Maya bridge must execute on the main thread")


def _cleanup_outputs(max_age=OUTPUT_MAX_AGE, now=None):
    """Delete spilled result/stdout files older than max_age seconds."""
    global _last_cleanup
    _last_cleanup = time.monotonic()
    now = time.time() if now is None else now
    removed = 0
    directory = Path(tempfile.gettempdir())
    for prefix in OUTPUT_PREFIXES:
        for path in directory.glob(prefix + "*"):
            try:
                if now - path.stat().st_mtime > max_age:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def execute_python(code=None, script_path=None, args=None, undo_chunk=False):
    if (code is None) == (script_path is None):
        raise ValueError("Supply exactly one of code or script_path")
    if args is not None and not isinstance(args, dict):
        raise TypeError("args must be an object")
    if type(undo_chunk) is not bool:
        raise TypeError("undo_chunk must be a boolean")
    filename = "<maya-mcp>"
    if script_path is not None:
        if not isinstance(script_path, str) or not Path(script_path).is_absolute():
            raise ValueError("script_path must be an absolute path on the Maya host")
        filename = str(Path(script_path).resolve(strict=True))
        with tokenize.open(filename) as handle:
            code = handle.read()
    if not isinstance(code, str) or not code.strip():
        raise ValueError("code must be a non-empty Python script")
    compiled = compile(code, filename, "exec")
    scope = {"__name__": "__main__", "__file__": filename, "args": args if args is not None else {}}
    if not undo_chunk:
        exec(compiled, scope, scope)
        return scope.get("result")
    import maya.cmds as cmds

    cmds.undoInfo(openChunk=True, chunkName="MayaMCP")
    try:
        exec(compiled, scope, scope)
    finally:
        cmds.undoInfo(closeChunk=True)
    return scope.get("result")


def _camera_shape(cmds, camera):
    if not isinstance(camera, str) or not cmds.objExists(camera):
        raise ValueError(f"Camera does not exist: {camera!r}")
    if cmds.nodeType(camera) == "camera":
        return camera
    shapes = cmds.listRelatives(camera, shapes=True, type="camera", fullPath=True) or []
    if not shapes:
        raise ValueError(f"Not a camera transform or shape: {camera!r}")
    return camera


def capture_viewport(path, panel=None, width=960, height=540, camera=None):
    import maya.cmds as cmds

    for name, value in (("width", width), ("height", height)):
        if type(value) is not int or not 64 <= value <= 2048 or value % 4:
            raise ValueError(f"{name} must be a multiple of 4 between 64 and 2048")
    if panel is None:
        panel = cmds.getPanel(withFocus=True)
    if not isinstance(panel, str) or panel not in (cmds.getPanel(type="modelPanel") or []):
        raise ValueError("Specify a valid model panel; query cmds.getPanel(type='modelPanel')")
    if Path(path).exists():
        raise FileExistsError(path)
    previous = None
    if camera is not None:
        camera = _camera_shape(cmds, camera)
        previous = cmds.modelPanel(panel, query=True, camera=True)
        cmds.modelPanel(panel, edit=True, camera=camera)
    try:
        cmds.playblast(
            completeFilename=path, format="image", compression="jpg",
            editorPanelName=panel, frame=cmds.currentTime(query=True),
            widthHeight=(width, height), percent=100, quality=80,
            viewer=False, offScreen=True, showOrnaments=False,
            throwOnError=True,
        )
    finally:
        if previous is not None:
            cmds.modelPanel(panel, edit=True, camera=previous)
    if not Path(path).is_file():
        raise RuntimeError("Maya did not write the requested viewport capture")
    return None


def _safe_repr(value):
    try:
        text = repr(value)
    except Exception as error:
        text = f"<repr failed: {type(error).__name__}>"
    return text[:REPR_LIMIT]


def _encode(result):
    text = json.dumps(result, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(text) <= INLINE_LIMIT:
        return text
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=OUTPUT_PREFIXES[0], suffix=".json", delete=False,
    ) as handle:
        handle.write(text)
        path = handle.name
    return json.dumps({
        "ok": result["ok"], "output_file": path, "output_chars": len(text),
        "note": "Full output stored locally. Read or summarize selected fields with execute_python.",
    }, separators=(",", ":"))


def dispatch(payload):
    """Always return a JSON string; executes on Maya's main thread."""
    try:
        _require_main_thread()
        request = json.loads(payload)
        if request.get("version") != PROTOCOL_VERSION:
            raise ValueError("Bridge protocol mismatch; reload the Maya bridge")
        session = request.get("session")
        if _instance is not None:
            if not isinstance(session, str) or not hmac.compare_digest(
                    session.encode("utf-8"), _instance["session"].encode("utf-8")):
                raise ValueError("Maya instance session mismatch; no script was executed")
        elif session is not None:
            raise ValueError("Maya instance session mismatch; no script was executed")
        arguments = request["arguments"]
        if not isinstance(arguments, dict):
            raise TypeError("arguments must be an object")
        functions = {"execute_python": execute_python, "capture_viewport": capture_viewport}
        operation = functions[request["operation"]]
        if time.monotonic() - _last_cleanup > CLEANUP_INTERVAL:
            with contextlib.suppress(Exception):
                _cleanup_outputs()
        with tempfile.SpooledTemporaryFile(
            mode="w+", encoding="utf-8", max_size=65536,
        ) as output:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                try:
                    value = operation(**arguments)
                except BaseException as error:
                    # Return SystemExit/KeyboardInterrupt too, rather than exiting Maya.
                    result = {"ok": False, "error": f"{type(error).__name__}: {error}",
                              "traceback": traceback.format_exc()}
                else:
                    try:
                        json.dumps(value, allow_nan=False)
                        result = {"ok": True, "result": value}
                    except (TypeError, ValueError, RecursionError) as error:
                        result = {
                            "ok": False, "script_completed": True,
                            "error": f"ResultNotSerializable: {error}",
                            "result_repr": _safe_repr(value),
                            "note": "The script ran to completion; only its result could not be "
                                    "returned. Use JSON types without NaN/infinity.",
                        }
            output.seek(0)
            preview = output.read(STDOUT_LIMIT + 1)
            if len(preview) > STDOUT_LIMIT:
                output.seek(0)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", prefix=OUTPUT_PREFIXES[1], suffix=".txt",
                    delete=False,
                ) as handle:
                    shutil.copyfileobj(output, handle)
                    result["stdout_file"] = handle.name
                result["stdout_truncated"] = True
            if preview:
                result["stdout"] = preview[:STDOUT_LIMIT]
        return _encode(result)
    except BaseException as error:
        return json.dumps({
            "ok": False, "error": f"{type(error).__name__}: {error}",
            "note": "Script may have partially executed; no rollback or retry was performed.",
        }, ensure_ascii=True, separators=(",", ":"))
