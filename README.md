# MayaMCP

A small local [MCP](https://modelcontextprotocol.io) server for Python scripting in
Autodesk Maya. It exposes two tools:

- `execute_python`: run inline Python or an absolute script path, with `args` and an
  explicit JSON `result`. Read selected fields of an existing result locally by ID.
- `capture_viewport`: return a JPEG, a labeled contact sheet, an ordered image
  sequence or the path to a local WebM playblast.

A resident bridge inside each Maya GUI listens on its own token-authenticated loopback
socket and runs scene operations on Maya's main thread. Job status is read locally.
There is no tool catalog scan, per-call library upload or persistent script scope.

[Agent skills](#agent-skills) · [Update an existing installation](#updating) · [Check versions](#diagnostics) · [Changelog](CHANGELOG.md)

This is a rewrite of [PatrickPalmer/MayaMCP](https://github.com/PatrickPalmer/MayaMCP):
the original per-feature tool catalog was replaced by two general tools.

## Requirements

- Autodesk Maya with its GUI (the bridge does not run in `mayapy`/batch mode).
  Review scripts target Maya 2027 with Python 3.10 or later.
- Python 3.10+ for the MCP server process, on the same machine as Maya.
- Git for updates from a clone. ZIP downloads support manual replacement.
- On shared Unix machines, set the same private per-user `TMPDIR` for Maya and
  the MCP client so other users do not share their registry or temporary files.

## Setup

### 1. Install the MCP server

```bash
git clone https://github.com/mattiaburati/maya-mcp.git
cd maya-mcp
```

On Windows, double-click **install.bat** with Python 3.10+ available as `python`.
It creates or reuses `.venv`, installs and checks dependencies, then prints the
paths for steps 2 and 3. It leaves Maya preferences and client configuration alone.

For manual installation on Windows (PowerShell), run these commands instead.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On macOS or Linux, use the following commands.

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

Pillow runs in the MCP environment only. The Maya bridge uses the standard library
and Maya APIs. The optional mask check requires the user's existing ngSkinTools2 installation.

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

Configure a local stdio server with absolute paths. For clients using `mcpServers`
JSON, adapt this example. On macOS and Linux use `.venv/bin/python` as the command.
Reload the client after editing its configuration.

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

Start the bridge in Maya. Check that the client exposes `execute_python` and
`capture_viewport`. Call `execute_python` with this read-only query. An unsaved
scene returns an empty string.

```json
{"code":"import maya.cmds as cmds\nresult = cmds.file(query=True, sceneName=True)"}
```

## Updating

Wait for running jobs, save your work and close Maya and the MCP client.
Keep the same installation path to reuse your configuration.

**First upgrade from 2.0.0 on Windows**

Open PowerShell in a clean clone of
[`mattiaburati/maya-mcp`](https://github.com/mattiaburati/maya-mcp) on `main`.
Check `git status` for local work. Run the second command only if the pull succeeds.

```powershell
git pull --ff-only origin main
.\install.bat
```

**Subsequent Windows updates**

Double-click **update.bat**. It checks the origin, branch and working tree,
fetches `main`, then fast-forwards and runs the updated installer. It stops on
local changes or independent commits. If dependency installation fails after
Git succeeds, fix the reported error and rerun `install.bat`.

**macOS and Linux**

On a clean `main` branch, run `git pull --ff-only origin main` and then
`./.venv/bin/python -m pip install -r requirements.txt`.

**ZIP installs**

Extract the [latest release](https://github.com/mattiaburati/maya-mcp/releases/latest)
into a fresh folder and follow setup from step 1, skipping the clone.
Update both paths if the folder changed. Keep any local edits separately.

Reopen Maya and start the bridge if it is not configured to start automatically.
Restart the MCP client. Version 2.0 used protocol 3. Version 2.2 uses protocol 4
and adds Pillow to the server environment. A fresh Maya process loads all updated
Python submodules. If you copied the optional agent skill, refresh the copy too.

## Diagnostics

Run this in PowerShell from the installation directory. On macOS or Linux use
`./.venv/bin/python src/maya_mcp_server.py --diagnostics`.

```powershell
.\.venv\Scripts\python.exe src\maya_mcp_server.py --diagnostics
```

The report shows the installed server version, protocol and registered Maya PIDs
with their bridge versions. It reads local registrations without sending a command
to Maya. An empty `bridges` array means no live registration was found. Older
bridges may have a `null` version. A protocol mismatch blocks calls. If the versions
differ, check the configured paths and restart both programs. Use step 4 to test
the actual connection.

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

`stop()` closes the bridge's own listener and removes its scene callbacks.
Follow the [update steps](#updating) when changing versions.

## Scripting contract

To execute code supply exactly one of `code` or `script_path`. Optional `args` is a JSON object.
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
| `guard` | Rejects an edit before execution if the inspected scene or any guarded node changed identity. |
| `job` | Reserves a unique local name for progress and the final reply. |

During inspection assign `result = scene.guard(["|root", "|Body"])` after importing
`from maya_review import scene`. Pass the returned key as `guard` on a later edit.
New/open invalidates the key even when the file path stays the same. A guard checks
identity only. It cannot detect edits to the same node or prevent a script from opening a file.

The [analysis examples](skills/maya-mcp/references/analysis.md) cover targeted
rig inspection, world-space motion, contacts, loops, skin weights and scene comparisons.
Call these as Python imports. Detailed rig reports and pre-edit snapshots stay on disk.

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

## Scene memory and dependency tracing

The Maya process remembers the four most recently inspected rig scopes. This
works across fresh script namespaces and client conversations in the same open
scene. Use these examples as separate `execute_python` requests.

```json
{"code":"from maya_review import scene\nresult = scene.context()"}
```

```json
{"code":"from maya_review import rig\nresult = rig.inspect(['|Controls','|root'], match='Wrist', save=True)"}
```

Structural edits invalidate the inventory. Channel locks, driver details, axes,
switch values, skins and animation layers are queried live. Saved reports are
historical snapshots. Opening a scene again starts a fresh inventory.

```json
{"code":"from maya_review import dependencies\nresult = dependencies.trace('|Controls|Wrist_CTRL.rotateX', types='joint', depth=6)"}
```

Set `direction="upstream"` to investigate drivers. Traces keep actual connections
and Maya-declared dependencies separate. Check `truncated` before drawing conclusions.

## Selective result reads

The frontend adds a short `result_id` to large responses alongside the existing
`output_file`. To retain smaller values too, use `from maya_review import results`
and assign `result = results.save(data)`. Pass the ID as `read` with optional
`args` to `execute_python`. This operation runs locally without selecting or waking Maya.

```json
{"read":"rig:REPORT_ID","args":{"path":["groups","control_candidates"],"match":"Wrist","fields":["locked","incoming"]}}
```

Use the raw result ID for script results, `rig:<report_id>` for saved inventories,
or `job:<name>` for completed Python jobs. Pass an older ID in `args.compare` to
request changed rows only. Continue with `args.offset` set to the returned `next`.
Responses carry `snapshot:true` even if the original Maya session has ended.
See [queries and limits](skills/maya-mcp/references/queries.md) for examples.

## Tracking longer operations

Either tool accepts a fresh `job` name (1–48 letters, digits, underscores or hyphens).
Calls still wait synchronously. A tracked script can call `progress(done, total)`.
If the wait times out, call **execute_python** with just the same job name.

```json
{"job":"jump_a"}
```

This reads the last known state or final reply without calling Maya, even while the
bridge is busy. A job name cannot be reused while retained. Pending or running records
can outlive a disconnected or crashed Maya. They do not prove the operation is still
running. Status reads never resubmit work. Local files are eligible for cleanup after
24 hours. Save any intended deliverables separately.

## Viewport capture

`capture_viewport` accepts `panel`, `camera`, `width` and `height`. Omit `panel` only
when a model panel has focus; otherwise list them with `cmds.getPanel(type='modelPanel')`.
`camera` temporarily switches the panel to that camera and restores the previous one
afterwards, even on failure. Dimensions must be multiples of 4 between 64 and 2048;
Maya can clamp them to the viewport size. Ornaments are hidden. The default capture
is a temporary 960 × 540 JPEG, removed after reading.

```json
{"panel":"modelPanel4","camera":"persp","start_frame":0,"end_frame":48,"trails":["COG"],"job":"jump_a"}
```

This returns one numbered sheet with at most 12 samples per camera. For a closer
look use `frames` or `mode="sequence"`. Use `compare="jump_a"` on a matching second
capture for side-by-side A/B or add `overlay=true` to blend. Tracked, comparison
and movie captures use the temporary job store.

```json
{"panel":"modelPanel4","mode":"animation","start_frame":0,"end_frame":48,"timeout":90}
```

The response contains a local path to a silent VP8 WebM, scene fps and inclusive
frame range. There is no automatic upload. Clients without a video reader can request
the image sheet and individual frames. See the [capture examples and limits](skills/maya-mcp/references/capture.md)
for multi-camera review, display presets, tracking, crops and contact markers.

## Agent skills

Every clone and source ZIP includes three optional skills. An agent can read
the linked instructions directly from the checkout.

| Skill | Use it for |
| --- | --- |
| [maya-mcp](skills/maya-mcp/SKILL.md) | Scene queries, guarded edits, pose checks and viewport review |
| [maya-animation](skills/maya-animation/SKILL.md) | Directing, blocking, refining and critiquing character animation |
| [maya-uv](skills/maya-uv/SKILL.md) | Planning seams, comparing unwraps and reviewing UV distortion |

The server installer leaves your agent configuration alone. To enable discovery
in Codex, link the folders from the repository root. Keep the checkout in place.
The links follow repository updates. If a destination already exists, keep your
customizations and compare it with the bundled version before switching.

**Windows PowerShell**

```powershell
$skills = Join-Path $HOME '.agents/skills'
New-Item -ItemType Directory -Force -Path $skills | Out-Null
foreach ($name in 'maya-mcp', 'maya-animation', 'maya-uv') {
    $target = Join-Path $skills $name
    if (Test-Path -LiteralPath $target) {
        Write-Warning "Already exists, leaving unchanged: $target"
        continue
    }
    New-Item -ItemType Junction -Path $target -Target (Resolve-Path "skills/$name").Path
}
```

**macOS or Linux**

```sh
mkdir -p "$HOME/.agents/skills"
for name in maya-mcp maya-animation maya-uv; do
    target="$HOME/.agents/skills/$name"
    if [ -e "$target" ] || [ -L "$target" ]; then
        echo "Already exists, leaving unchanged: $target"
        continue
    fi
    ln -s "$PWD/skills/$name" "$target"
done
```

Start a new agent session and try `Use $maya-uv to review the selected mesh without editing it.`
Live work requires the configured Maya bridge. The optional UV solver and
3D previews run in a separate Blender process (tested with Blender 5.2).
If you copy the UV skill instead of linking it, set `MAYAMCP_SRC` to the absolute
path of this checkout's `src` directory in the environment running Blender.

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
