"""Two-tool MCP frontend for a local Maya Python bridge."""

import asyncio
import base64
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ImageContent, TextContent, Tool, ToolAnnotations

from maya_mcp_bridge import PROTOCOL_VERSION, MAX_MESSAGE
import maya_mcp_instances as instances

__version__ = "2.0.0"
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

TARGET_PROPERTY = {"type": "integer", "minimum": 1,
                   "description": "Internal Maya PID. Ask the user by scene name/path from maya_instances, then use its PID."}

TOOLS = [
    Tool(
        name="execute_python",
        description=(
            "Run Python in Maya. Supply code OR an absolute script_path on the Maya host. "
            "args is a dict in a fresh script scope; assign JSON-serializable result. "
            "Batch work and return summaries. Large output is stored in a local file. "
            "No automatic rollback, save, or retry; errors may leave partial edits. "
            "undo_chunk=true makes the script's edits one Undo step. "
            "timeout (seconds) only stops waiting; Maya keeps running."
            " With multiple Maya instances, ambiguity errors include current scenes in maya_instances."
            " Ask the user by scene name/path, then pass the matching maya_pid."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "minLength": 1},
                "script_path": {"type": "string", "minLength": 1},
                "args": {"type": "object"},
                "undo_chunk": {"type": "boolean", "default": False},
                "timeout": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_TIMEOUT},
                "maya_pid": TARGET_PROPERTY,
            },
            "oneOf": [{"required": ["code"]}, {"required": ["script_path"]}],
            "additionalProperties": False,
        },
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False,
        ),
    ),
    Tool(
        name="capture_viewport",
        description=(
            "Return a JPEG of the current frame from a Maya model panel. "
            "Omit panel only when a model panel has focus. No scene edits; "
            "camera temporarily switches the panel's camera and restores it."
            " Ambiguity errors include current scenes in maya_instances; ask by scene name/path."
            " maya_pid selects the Maya instance for this and later calls."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "maya_pid": TARGET_PROPERTY,
                "panel": {"type": "string", "minLength": 1},
                "camera": {"type": "string", "minLength": 1},
                "width": {"type": "integer", "minimum": 64, "maximum": 2048,
                          "multipleOf": 4, "default": 960},
                "height": {"type": "integer", "minimum": 64, "maximum": 2048,
                           "multipleOf": 4, "default": 540},
            },
            "additionalProperties": False,
        },
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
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
        return send_request(operation, arguments, selected["port"], selected["session"],
                            timeout=timeout)


def send_request(operation, arguments, port, session, timeout=TIMEOUT):
    """Send one request to a known endpoint; callers hold the connection lock."""
    payload = encode_request(operation, arguments, session)
    with socket.create_connection((HOST, port), timeout=timeout) as client:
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
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(
            result, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ))],
        isError=not result["ok"],
    )


def call(operation, arguments):
    try:
        if operation == "execute_python":
            return text_result(request(operation, arguments))
        if operation != "capture_viewport":
            raise ValueError(f"Unknown tool: {operation}")
        with tempfile.TemporaryDirectory(prefix="maya-mcp-capture-") as directory:
            path = Path(directory) / "viewport.jpg"
            result = request(operation, {**arguments, "path": str(path)})
            if not result["ok"]:
                return text_result(result)
            data = path.read_bytes()
            if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                raise ValueError("Maya did not produce a complete JPEG")
            return CallToolResult(content=[ImageContent(
                type="image", mimeType="image/jpeg",
                data=base64.b64encode(data).decode("ascii"),
            )])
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
            "note": "Execution may have occurred. Inspect Maya before repeating a mutation; no retry was made.",
        })


@server.list_tools()
async def list_tools():
    return TOOLS


@server.call_tool()
async def call_tool(name: str, arguments: dict):
    return await asyncio.to_thread(call, name, arguments)


async def main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
