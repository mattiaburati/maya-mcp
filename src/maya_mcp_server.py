"""Two-tool MCP frontend for a local Maya Python bridge."""

import argparse
import asyncio
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ImageContent, TextContent, Tool, ToolAnnotations

from maya_mcp_bridge import MAX_MESSAGE, PROTOCOL_VERSION, __version__
import maya_mcp_instances as instances
from maya_review import artifacts, images, results

HOST = "127.0.0.1"
TIMEOUT = float(os.environ.get("MAYA_MCP_TIMEOUT", "30"))
PROBE_TIMEOUT = float(os.environ.get("MAYA_MCP_PROBE_TIMEOUT", "3"))
MAX_TIMEOUT = 86400
SCENE_QUERY = "import maya.cmds as cmds\nresult = cmds.file(query=True, sceneName=True)"
server = Server("MayaMCP", version=__version__)
# Serialize even if an awaiting MCP request is cancelled while its worker runs.
_connection_lock = threading.Lock()
_selected_instance = None

if "MAYA_MCP_PORT" in os.environ:
    print("MayaMCP: MAYA_MCP_PORT is no longer supported and is ignored; "
          "instances are discovered from their registrations.", file=sys.stderr)

_STRING = {"type": "string", "minLength": 1}
_COMMON = {
    "maya_pid": {"type": "integer", "minimum": 1},
    "timeout": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_TIMEOUT},
    "job": {"type": "string", "pattern": f"^{artifacts.KEY_PATTERN}$"},
}
_DIMENSION = {"type": "integer", "minimum": 64, "maximum": 2048, "multipleOf": 4}
_NODES = {"type": "array", "items": _STRING, "minItems": 1, "maxItems": 6}

TOOLS = [
    Tool(
        name="execute_python",
        description=(
            "Maya: code or absolute script_path, dict args, assign JSON result. "
            "guard from maya_review.scene.guard(nodes). No rollback/retry. Timeout (s) leaves Maya running. "
            "Unique job tracks work, job alone polls. Local read=result_id with args path/fields/match/offset/limit/compare."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                **_COMMON, "code": _STRING, "script_path": _STRING, "args": {"type": "object"},
                "undo_chunk": {"type": "boolean"}, "guard": _STRING, "read": _STRING,
            },
            "oneOf": [{"required": ["code"]}, {"required": ["script_path"]},
                      {"required": ["job"], "maxProperties": 1},
                      {"required": ["read"], "maxProperties": 2}],
            "additionalProperties": False,
        },
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False,
        ),
    ),
    Tool(
        name="capture_viewport",
        description=(
            "Maya JPEG. Range defaults to a 12-frame sheet. Animation returns a local WebM path. "
            "Use job to retain, compare with a prior job. Choose instances by scene name."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                **_COMMON, "panel": _STRING,
                "camera": {"oneOf": [_STRING, {**_NODES, "maxItems": 4}]},
                "width": {**_DIMENSION, "default": 960},
                "height": {**_DIMENSION, "default": 540},
                "mode": {"enum": ["frame", "sequence", "contact_sheet", "animation"]},
                "frames": {"type": "array", "items": {"type": "integer"}, "maxItems": 24},
                "start_frame": {"type": "integer"}, "end_frame": {"type": "integer"},
                "preset": {"enum": ["mesh", "skeleton", "wireframe", "silhouette"]},
                "trails": _NODES, "plants": {"type": "object"}, "focus": _NODES,
                "compare": _STRING, "overlay": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False,
        ),
    ),
]


def encode_request(operation, arguments, session):
    payload = json.dumps(
        {"version": PROTOCOL_VERSION, "operation": operation, "arguments": arguments,
         "session": session},
        ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("ascii") + b"\n"
    if len(payload) > MAX_MESSAGE:
        raise ValueError("Request exceeds the bridge limit; use script_path and smaller args")
    return payload


class MayaInstanceSelectionError(ValueError):
    def __init__(self, message, candidates, issues=()):
        scenes = [entry["scene_name"] for entry in candidates]
        text = message + " Available scenes: " + json.dumps(scenes, ensure_ascii=False)
        if issues:
            text += " Registry issues: " + "; ".join(issues)
        super().__init__(text)
        self.candidates = candidates
        self.issues = list(issues)


def selection_error(message, available, issues=()):
    """Read current scene identities without executing the requested operation.

    Each probe has a short deadline so one busy Maya cannot block the choice.
    """
    candidates = []
    for entry in available:
        candidate = {"maya_pid": entry["pid"]}
        try:
            response = send_request("execute_python", {"code": SCENE_QUERY},
                                    entry["port"], entry["session"], timeout=PROBE_TIMEOUT)
            scene = response.get("result")
            if not response["ok"] or not isinstance(scene, str):
                raise RuntimeError(response.get("error") or "invalid scene name response")
            candidate.update(scene_name=Path(scene).name if scene else "Untitled", scene=scene)
        except Exception as error:
            candidate.update(scene_name=None, scene=None,
                             unavailable=f"{type(error).__name__}: {error}")
        candidates.append(candidate)
    return MayaInstanceSelectionError(message, candidates, issues)


def select_instance(maya_pid):
    global _selected_instance
    if maya_pid is not None and (type(maya_pid) is not int or maya_pid <= 0):
        raise ValueError("maya_pid must be a positive integer")
    issues = []
    available = instances.discover(protocol=PROTOCOL_VERSION, issues=issues)
    if maya_pid is not None:
        selected = next((entry for entry in available if entry["pid"] == maya_pid), None)
        if selected is None:
            raise selection_error(f"Maya PID {maya_pid} is not registered. Choose a Maya scene.",
                                  available, issues)
        _selected_instance = selected
    elif _selected_instance is not None:
        if _selected_instance not in available:
            raise selection_error("Selected Maya session ended. Choose a Maya scene explicitly.",
                                  available, issues)
    elif len(available) == 1:
        _selected_instance = available[0]
    else:
        message = ("Choose a Maya scene explicitly." if available else
                   "No registered Maya instances. Start maya_mcp_bridge in each Maya GUI.")
        raise selection_error(message, available, issues)
    return _selected_instance


def request(operation, arguments):
    arguments = dict(arguments)
    maya_pid = arguments.pop("maya_pid", None)
    timeout = arguments.pop("timeout", None)
    if timeout is None:
        timeout = TIMEOUT
    elif (type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT):
        raise ValueError(f"timeout must be a number of seconds in (0, {MAX_TIMEOUT}]")
    with _connection_lock:
        selected = select_instance(maya_pid)
        if "job" in arguments:
            folder = artifacts.create("job", arguments.pop("job"))
            artifacts.write(folder / "status.json", {"state": "pending"})
            display = {k: arguments.pop(k) for k in ("compare", "overlay") if k in arguments}
            artifacts.write(folder / "request.json", {"operation": operation, **display})
            arguments["job_dir"] = str(folder)
            if operation == "capture_viewport":
                arguments["path"] = str(folder / "viewport.jpg")
        return send_request(operation, arguments, selected["port"], selected["session"],
                            timeout=timeout)


def send_request(operation, arguments, port, session, timeout=TIMEOUT):
    """Send one request to a known endpoint; callers hold the connection lock."""
    try:
        payload = encode_request(operation, arguments, session)
        connection = socket.create_connection((HOST, port), timeout=timeout)
    except (ValueError, TypeError, OSError, OverflowError) as error:
        if "job_dir" not in arguments:
            raise
        failure = {"ok": False, "error": f"{type(error).__name__}: {error}",
                   "note": "The request was not sent to Maya."}
        artifacts.Job(arguments["job_dir"]).update("failed", response=failure)
        return failure
    # From sendall onward the bridge alone owns the job result. Even a socket
    # error here cannot establish whether the operation ran.
    with connection as client:
        deadline = time.monotonic() + timeout
        client.sendall(payload)
        response = bytearray()
        while b"\n" not in response:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Maya response deadline exceeded; Maya may still be executing")
            client.settimeout(remaining)
            data = client.recv(65536)
            if not data:
                raise ConnectionError("Maya closed the connection before completing its response")
            response.extend(data)
            if len(response) > MAX_MESSAGE:
                raise ValueError("Maya response exceeds the bridge limit")
    response_text = response.split(b"\n", 1)[0].decode("utf-8", errors="replace")
    try:
        result = json.loads(response_text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Maya returned a non-JSON response: {response_text[:2000]}") from error
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError("Invalid Maya bridge response; check the loaded bridge version")
    return result


def text_result(result):
    if "output_file" in result:
        result = {**result, "result_id": results.key_for(result["output_file"]),
                  "note": "Page locally via read=result_id and args."}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(
            result, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ))],
        isError=not result["ok"],
    )


def _capture_result(folder, result, compare=None, overlay=False):
    if not result["ok"]:
        return text_result(result)
    if result["result"] is None:
        data = (folder / "viewport.jpg").read_bytes()
        if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            raise ValueError("Maya did not produce a complete JPEG")
        frames = [data]
    elif result["result"]["mode"] == "animation":
        meta = artifacts.read(folder / "manifest.json")
        return text_result({"ok": True, "video": str(folder / "clip.webm"),
                            "range": meta["times"], "fps": meta["fps"]})
    else:
        frames = images.render(folder, compare, overlay)
    return CallToolResult(content=[
        ImageContent(type="image", mimeType="image/jpeg", data=base64.b64encode(frame).decode("ascii"))
        for frame in frames
    ])


def _status(job):
    folder = artifacts.directory("job", job)
    status = artifacts.read(folder / "status.json")
    response = status.pop("response", None)
    if response is None:
        return text_result({"ok": True, **status})
    settings = artifacts.read(folder / "request.json")
    if settings.pop("operation") == "capture_viewport" and response["ok"]:
        return _capture_result(folder, response, **settings)
    return text_result({**response, **status})


def _read_result(arguments):
    try:
        if arguments.keys() - {"read", "args"}:
            raise ValueError("read accepts only args")
        page = results.read(arguments["read"], **arguments.get("args", {}))
        return text_result({"ok": True, "snapshot": True, "result": page})
    except FileNotFoundError:
        return text_result({"ok": False, "error": "Unknown or expired result ID"})
    except (ValueError, TypeError, OSError) as error:
        return text_result({"ok": False, "error": str(error)})


def call(operation, arguments):
    arguments = dict(arguments)
    try:
        if operation == "execute_python":
            if "read" in arguments:
                return _read_result(arguments)
            if arguments.keys() == {"job"}:
                return _status(arguments["job"])
            return text_result(request(operation, arguments))
        if operation != "capture_viewport":
            raise ValueError(f"Unknown tool: {operation}")
        compare = arguments.get("compare")
        overlay = arguments.get("overlay", False)
        if overlay and not compare:
            raise ValueError("overlay requires a comparison job")
        movie = arguments.get("mode") == "animation"
        if compare:
            before = artifacts.directory("job", compare)
            if movie or artifacts.read(before / "status.json")["state"] != "completed":
                raise ValueError("Compare completed image captures only")
            if artifacts.read(before / "manifest.json")["mode"] == "animation":
                raise ValueError("Cannot compare movie jobs")
        if movie or compare:
            arguments.setdefault("job", secrets.token_hex(8))
        if "job" in arguments:
            result = request(operation, arguments)
            return _capture_result(artifacts.directory("job", arguments["job"]), result, compare, overlay)
        arguments.pop("overlay", None)
        with tempfile.TemporaryDirectory(prefix="maya-mcp-capture-") as directory:
            path = Path(directory) / "viewport.jpg"
            result = request(operation, {**arguments, "path": str(path)})
            return _capture_result(path.parent, result)
    except MayaInstanceSelectionError as error:
        response = {
            "ok": False, "error": str(error), "maya_instances": error.candidates,
            "note": "Ask the user to choose by scene name/path, then pass its maya_pid. "
                    "The requested operation was not executed.",
        }
        if error.issues:
            response["registry_issues"] = error.issues
        return text_result(response)
    except Exception as error:
        return text_result({
            "ok": False,
            "error": f"{type(error).__name__}: {error}",
            **({"job": arguments["job"]} if "job" in arguments else {}),
            "note": "Execution may have occurred. Inspect Maya before repeating a mutation; no retry was made.",
        })


@server.list_tools()
async def list_tools():
    return TOOLS


@server.call_tool()
async def call_tool(name: str, arguments: dict):
    return await asyncio.to_thread(call, name, arguments)


def diagnostics():
    """Report installed and registered versions without connecting to Maya."""
    issues = []
    bridges = []
    for entry in instances.discover(issues=issues):
        version = entry.get("bridge_version")
        protocol = entry.get("protocol")
        if protocol != PROTOCOL_VERSION:
            status = "protocol_mismatch"
        elif version is None:
            status = "unknown_version"
        elif version != __version__:
            status = "version_mismatch"
        else:
            status = "match"
        bridges.append({"maya_pid": entry["pid"], "bridge_version": version,
                        "protocol": protocol, "status": status})
    return {"server_version": __version__, "protocol": PROTOCOL_VERSION,
            "bridges": bridges, "registry_issues": issues}


async def main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"MayaMCP {__version__}")
    parser.add_argument("--diagnostics", action="store_true",
                        help="Print server and registered bridge versions, then exit.")
    if parser.parse_args().diagnostics:
        print(json.dumps(diagnostics(), indent=2))
    else:
        asyncio.run(main())
