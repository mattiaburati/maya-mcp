# MayaMCP development notes

## Architecture

| File | Runs in | Role |
|---|---|---|
| `src/maya_mcp_server.py` | MCP client process (stdio) | Exposes `execute_python` and `capture_viewport`, selects the Maya instance, sends one request per call. |
| `src/maya_mcp_bridge.py` | Maya GUI | Standard-library-only listener; authenticates requests and runs them on Maya's main thread. |
| `src/maya_mcp_instances.py` | Both | Per-user registry of running bridges (PID, port, protocol, session secret). |

Request flow:

1. The server discovers registrations, picks the pinned/explicit/only instance, and
   connects to `127.0.0.1:<port>`.
2. It sends one line of JSON: `{"version", "session", "operation", "arguments"}`.
3. The bridge's listener thread rejects anything that is not valid JSON with the current
   protocol and the matching session secret (`hmac.compare_digest`), before touching Maya.
4. Accepted requests run through `maya.utils.executeInMainThreadWithResult(dispatch, ...)`.
   `dispatch` always returns a JSON string, never raises.
5. The reply is one line of JSON. Large outputs spill to temporary files that the bridge
   deletes after 24 hours.

Design rules:

- No automatic retry, rollback, Undo, save or scene-state restoration. A failed or
  timed-out mutation must be inspected, never repeated automatically.
- Ambiguous instance selection fails before executing the requested operation.
- The selected instance is pinned until the user explicitly chooses another.
- Two tools only: the catalog stays around 1 KB of schema instead of a large per-feature
  tool list. New capabilities belong in scripts, not in new tools.

`PROTOCOL_VERSION` (currently 3) must change whenever the wire format changes. The server
skips registrations with another protocol and reports them as `registry_issues`.

## Tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```

Requires the MCP SDK (`requirements.txt`). Maya modules are mocked. One test starts a
real loopback listener and checks an authenticated roundtrip, rejection of HTTP and
wrong-session input, and `stop()`.

## Verified in Maya

Maya 2027 GUI, untitled scene, through the real MCP stdio server:

- scripts run on the main thread; set/NaN results return `script_completed` with stdout;
- one `undo_chunk` call creating two nodes is removed by a single `cmds.undo()`;
- `capture_viewport(panel=..., camera=...)` returns a valid JPEG and restores the panel camera;
- HTTP, raw MEL and wrong-session probes to the live port are rejected;
- scene path, modified flag, selection, time, node count and panel cameras match
  before/after (the modified flag was reset after the Undo test).

Not yet verified live: the visible effect of the camera switch in a populated scene,
upgrading a running pre-2.0 (Command Port) bridge with reload + `stop()`/`start()`,
and simultaneous routing between two live protocol-3 instances.
