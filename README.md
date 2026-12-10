# MayaMCP

A small local [MCP](https://modelcontextprotocol.io) server for Python scripting in
Autodesk Maya. It exposes two tools:

- `execute_python`: run inline Python or an absolute script path, with `args` and an
  explicit JSON `result`.
- `capture_viewport`: return the current frame of a model panel as a JPEG image
  (default 960 x 540).

A resident bridge inside each Maya GUI listens on its own token-authenticated loopback
socket and runs every request on Maya's main thread. Each call is one request/response:
no tool catalog scan, source bundling, per-call library upload or persistent script globals.

This is a rewrite of [PatrickPalmer/MayaMCP](https://github.com/PatrickPalmer/MayaMCP):
the original per-feature tool catalog was replaced by two general tools.

## Requirements

- Autodesk Maya with its GUI (the bridge does not run in `mayapy`/batch mode).
- Python 3.10+ for the MCP server process, on the same machine as Maya.

## Setup

### 1. Install the MCP server

```bash
git clone https://github.com/mattiaburati/maya-mcp.git
cd maya-mcp
python -m venv .venv
```

On Windows (PowerShell):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On macOS or Linux:

```bash
./.venv/bin/python -m pip install -r requirements.txt
```

### 2. Start the bridge in Maya

Run this once per Maya session in a **Python** tab of the Script Editor, replacing the
path with your checkout's `src` folder:

```python
import sys, importlib
sys.path.insert(0, r"/path/to/MayaMCP/src")
import maya_mcp_bridge
importlib.reload(maya_mcp_bridge)
maya_mcp_bridge.start()
```

To start it automatically, put the same code in `Documents/maya/scripts/userSetup.py`
and defer it until the UI exists:

```python
import maya.utils

def _start_maya_mcp():
    import sys
    sys.path.insert(0, r"/path/to/MayaMCP/src")
    import maya_mcp_bridge
    maya_mcp_bridge.start()

maya.utils.executeDeferred(_start_maya_mcp)
```

### 3. Configure your MCP client

Configure a local stdio server in the client running on the Maya computer. Use the absolute paths to the virtual environment's Python and to `src/maya_mcp_server.py`. The shape below is for clients that use `mcpServers` JSON. On macOS or Linux, the interpreter is `.venv/bin/python`. Reload the client after editing its configuration.

```json
{
  "mcpServers": {
    "MayaMCP": {
      "command": "/path/to/MayaMCP/.venv/Scripts/python.exe",
      "args": ["/path/to/MayaMCP/src/maya_mcp_server.py"]
    }
  }
}
```

Optional server environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `MAYA_MCP_TIMEOUT` | 30 | Seconds to wait for a Maya response. |
| `MAYA_MCP_PROBE_TIMEOUT` | 3 | Seconds to wait when reading scene names to resolve ambiguity. |

A timeout stops waiting, not Maya execution. The server never repeats a request.

### 4. Verify the connection

With Maya open and the bridge started, check that the client exposes `execute_python` and `capture_viewport`. Call `execute_python` with `import maya.cmds as cmds; result = cmds.file(query=True, sceneName=True)` to read the current scene path. An unsaved scene returns an empty string.

## Security

The bridge executes trusted Python with the Maya user's permissions; it is not a sandbox.
It binds to `127.0.0.1` only. Do not expose or forward the port to a network.

It does not use Maya's MEL Command Port. It accepts only newline-delimited JSON requests
carrying a random per-session secret, compared in constant time. Anything else
(including HTTP requests a web page could send to localhost, or raw MEL) is rejected
before reaching Maya. The secret is stored in the per-user registry file described below.
Maya's global script security preferences are not changed. `start(security_warning=...)`
is still accepted for compatibility but has no effect.

## Multiple Maya instances

`start()` registers the Maya PID, port, protocol version and session secret in the
temporary `maya-mcp-instances` directory of the current user (owner-only on POSIX).
Registrations of exited or crashed processes are removed during discovery; unreadable
registrations and bridges running an older protocol are skipped and reported as
`registry_issues`.

With one instance, calls go to it. With several, a call without a target fails
**before** executing anything and returns `maya_instances` entries with `scene_name`,
full `scene` path and `maya_pid` (a busy instance is listed with `scene_name: null` and
an `unavailable` reason). The agent should ask the user to choose by scene name, then
pass `maya_pid`:

```json
{"maya_pid": 12345, "code": "import maya.cmds as cmds\nresult = cmds.file(q=True, sn=True)"}
```

The chosen instance stays selected for later calls and is never switched automatically.
If that Maya closes, the next call asks again.

`stop()` closes only the bridge's own listener. After changing bridge code, run
`importlib.reload(maya_mcp_bridge)` in Maya; a running listener picks up the reloaded
functions. When `PROTOCOL_VERSION` changes, also call `stop()` and `start()` (which also
closes a Command Port left by a pre-2.0 bridge), then restart the MCP client.

## Scripting contract

Supply exactly one of `code` or `script_path`; optional `args` is a JSON object.
Script paths are absolute on the Maya host and honor Python encoding declarations.
Each call runs in a fresh namespace with `args`, `__file__` and `__name__ = "__main__"`.
Put reusable modules on Maya's Python path.

```json
{"code": "import maya.cmds as cmds\nresult = {'scene': cmds.file(q=True, sn=True), 'selection': cmds.ls(sl=True, long=True)}"}
```

```json
{"script_path": "C:/work/maya/build_asset.py", "args": {"name": "Crate", "size": 2}}
```

| Option | Effect |
|---|---|
| `undo_chunk: true` | Wraps the script in one named Undo chunk (closed even on errors), so the whole edit is one Ctrl+Z. |
| `timeout` | Per-call wait in seconds, for long operations such as bakes. |
| `maya_pid` | Selects the target Maya instance for this and later calls. |

Assign a small JSON-serializable `result`; no assignment means `result: null`.
A result that is not serializable (sets, Maya objects, NaN/infinity) returns
`ok: false` with `script_completed: true`, a bounded `result_repr` and captured stdout:
the script ran, only its result was not returned.

There is no automatic save, rollback, scene-state restoration or retry. Errors can leave
partial edits. Undo does not cover file writes, saves or every Maya API operation.

Responses are compact JSON text with `ok`, `result` and non-empty `stdout`; errors also
set MCP `isError`. Stdout beyond 2,000 characters is saved to a temporary `.txt` file
with a preview, and envelopes beyond 12,000 characters are saved to a temporary `.json`
file whose path is returned. The bridge deletes these files after 24 hours.

## Viewport capture

`capture_viewport` accepts `panel`, `camera`, `width` and `height`. Omit `panel` only
when a model panel has focus; otherwise list them with `cmds.getPanel(type='modelPanel')`.
`camera` temporarily switches the panel to that camera and restores the previous one
afterwards, even on failure. Dimensions must be multiples of 4 between 64 and 2048;
Maya can clamp them to the viewport size. Ornaments are hidden and the temporary image
is deleted after reading.

## Agent skill

[skills/maya-mcp/SKILL.md](skills/maya-mcp/SKILL.md) is an agent skill describing how
to use the two tools efficiently and safely.

## Development

```bash
python -m unittest discover -s tests -p "test_*.py"
```

Run this with an interpreter that has `requirements.txt` installed. The tests cover
execution, isolation, file scripts, output limits, authentication, a real loopback socket
roundtrip, discovery robustness and transport behavior without Maya. See
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the design and what was verified in Maya.

## License

MIT, see [LICENSE](LICENSE). Not affiliated with Autodesk.
