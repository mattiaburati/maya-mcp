---
name: maya-mcp
description: Use MayaMCP to inspect or edit a live Maya scene with Python and capture its viewport. Skip general Maya advice and server development unless a live check is needed.
---

# MayaMCP

Discover the live `execute_python` and `capture_viewport` schemas once per connection.
Do not assume that an older running server exposes the new tools.

## Execute efficiently

- Use `execute_python(code=...)` for short work or `script_path` plus `args` for a reusable local file. Supply exactly one source. Scripts receive `args`; assign a small JSON-serializable `result`.
- Each script starts with a fresh namespace. Use explicit files/modules for reuse, not globals from previous calls. Scripts run on Maya's main thread with its user permissions.
- Batch related commands. Filter, aggregate and compare inside Maya; return counts, exact identities and relevant mismatches, not full scene or keyframe dumps. Prefer `result` to printing.
- Start with a small query for scene identity and task-relevant context. Use exact node/plug identities, inspect locks and incoming drivers, and use actual rig controls rather than guessed names.
- Use native `maya.cmds` and `maya.api.OpenMaya`. Reuse verified APIs; inspect installed documentation for unresolved signatures. Do not invent wrappers or recreate a large tool catalog.

```python
import maya.cmds as cmds
result = {"scene": cmds.file(q=True, sn=True), "selection": cmds.ls(sl=True, long=True)}
```

## State and errors

There is no automatic rollback, save or state restoration. For scene edits, pass `undo_chunk: true` so the user can undo the whole edit in one step. Preserve relevant selection/time/context explicitly. Undo does not cover arbitrary Python, file operations or every Maya API operation.

Stay within the user's requested edits and file outputs. Do not implicitly save, overwrite, unlock rig channels or replace connections. Errors can leave partial edits. Inspect the state after a failure or timeout before deciding the next action; never automatically rerun a mutation.

Check MCP `isError` and JSON `ok`. `script_completed: true` means the script ran but its `result` was not JSON-serializable (sets, Maya objects, NaN); do not rerun it, convert the value instead. For long operations (bakes, simulations), pass a larger `timeout`; a timeout never stops Maya. Large results return `output_file`; long stdout returns `stdout_file` with a marked preview. Read selected data through Python and summarize it locally rather than forwarding complete files. Temporary artifacts are not durable storage.

## Verify

Return targeted readback from the script and use independent queries where needed. Use `capture_viewport` for visual work: default 960 x 540 is usually enough. Query model panel names explicitly when no model panel has focus. `camera` captures through a specific camera and restores the panel afterwards. Capture only useful checkpoints, not every edit. Numeric checks do not establish visual quality.

## Connection

The MCP frontend and Maya share the local filesystem. Each resident `maya_mcp_bridge` registers its PID and a token-authenticated loopback socket. With multiple instances, an ambiguity error reads current scene identities and returns `maya_instances` with `scene_name`, `scene` path and internal `maya_pid`; it does not execute the requested operation. An entry with `scene_name: null` is busy or unreachable; `registry_issues` names bridges that must be reloaded. Ask the user to choose by scene name/path, not PID. Use the matching `maya_pid` internally on either tool and inspect its scene before editing. The selection stays pinned for later calls; if that session ends, choose explicitly again. Never infer the target from window focus or silently switch scenes. Follow the checkout README for startup/reload; do not restart Maya or replace an existing port without task authorization. After server changes, the client must refresh its catalog. Report code, connection and viewport verification separately.
