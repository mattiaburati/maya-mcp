# MayaMCP development notes

## Architecture

| File | Runs in | Role |
|---|---|---|
| `src/maya_mcp_server.py` | MCP client process (stdio) | Exposes `execute_python` and `capture_viewport`, selects the instance and handles local job reads. |
| `src/maya_mcp_bridge.py` | Maya GUI | Standard-library-only listener; authenticates requests and runs them on Maya's main thread. |
| `src/maya_mcp_instances.py` | Both | Per-user registry of running bridges (PID, port, protocol, session secret). |
| `src/maya_review/artifacts.py` | Both | Temporary reports, job directories and atomic status updates. |
| `src/maya_review/scene.py` | Maya | Scene generation, exact node resolution and edit guards. |
| `src/maya_review/viewport.py` | Maya | Offscreen JPEG and VP8 WebM playblasts, projections and scoped panel state. |
| `src/maya_review/images.py` | MCP frontend | Pillow composition of labeled sheets, crops, projected paths and A/B results. |
| `src/maya_review/{rig,motion,pose,compare}.py` | Maya | Bounded inspections, pose audits and comparisons. |
| `src/maya_review/{uv_flow,meshquery}.py` | Maya or Python | Mesh snapshots, seam planning and UV diagnostics. Only snapshot collection requires Maya. |
| `src/maya_review/dependencies.py` | Maya | Plug-level DG traversal, path filtering and evidence of truncation. |
| `src/maya_review/results.py` | Both | Compatible JSON spill files and bounded local projections and comparisons. |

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
- Maintain two tools. Keep domain-specific logic in importable scripts and load usage
  examples on demand. Check both serialized tool metadata and the default skill when
  measuring context cost.

`PROTOCOL_VERSION` (currently 4) must change whenever the wire format changes. The server
skips registrations with another protocol and reports them as `registry_issues`.

## Protocol 4

- The optional `guard` key refers to the scene generation and expected UUIDs saved
  during inspection. New/open callbacks change the generation even on a same-path
  reload. The check runs on the main thread before the script or Undo chunk starts.
- A named job reserves its directory after instance selection. The frontend stores
  display options and passes `job_dir` to Maya. Only the bridge writes status after
  sending begins. A reply timeout cannot safely change this state. A job-only
  `execute_python` call reads status outside the connection lock and never dispatches.
- An ordinary frame still uses a temporary JPEG. Review captures write numbered
  images or `clip.webm` and a manifest alongside the requested path. Only selected
  images or a short video descriptor cross MCP. Keep image composition out of Maya.
- The capture operation brackets temporary camera, display, time and Undo recording
  changes. On a clean scene, a small offscreen playblast restores time because
  `currentTime` can set the modified flag. Never reset that flag in the capture code.
  General Python scripts remain responsible for their own state.
- The frontend and bridge share local temporary storage. Cleanup is opportunistic
  at startup and during requests. A video reader is a separate client capability.

## Version 2.2

`maya_mcp_bridge.__version__` is the release version used by both processes.
The bridge records it as optional `bridge_version` metadata at startup.
The frontend's `--diagnostics` mode uses unfiltered local discovery and reports
only the PID, versions and their comparison for each bridge. Older registrations
can lack a version. Only protocol compatibility controls normal routing.

The bridge request and response format is unchanged. The frontend derives the
result ID from the existing temporary file name. `execute_python(read=..., args=...)`
reads local JSON before taking the connection lock. Never forward a read to Maya.
Reads take literal keys or indices, never file paths or expressions. They load the
stored JSON locally, limiting returned rows and text. A saved report can outlive
its scene. Only live inspection and guards establish current identity.

Rig memory is scoped to the resident Maya process. The first inspection subscribes
to DAG, DG connection, name, namespace, reference, import and Undo/Redo events.
Callbacks clear the four-entry cache without querying Maya mid-edit. The next
inspection rebuilds the affected information. New/open also rotates the scene
generation. Stop removes both callback sets. Only paths, types, controller tags,
constraint membership and name pairing are cached. Pose, locks, user attributes,
shape visibility flags, switches, driver plugs, layers and skin details stay live.
Unfiltered summaries skip expensive per-node details. A saved report still records
the entire inspected scope.

Dependency queries use Maya's breadth-first plug iterator. A reported path can
contain both actual wires and conservative internal dependencies. Counting actual
wires preserves the requested depth across conversion nodes. Limit traversal to
2,048 visits, 12 wires of depth and 50 matched paths. Reconverging paths may be
merged by Maya. The report is unsuitable as proof of numerical motion.

## Distribution

The Windows installer creates or reuses the checkout's `.venv`. Test it in a
fresh folder and after a fast-forward from the previous release. Run the tests
with that environment and check `--version`, `--diagnostics` and stdio startup.
The updater reads the Git state before fetching. Never stash, discard, rebase or
force local work. Run the new installer only after a successful fast-forward.
Keep the first-upgrade instructions in the release notes for users without the scripts.

## Tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```

Requires the MCP SDK and Pillow (`requirements.txt`). Updater tests use local Git
when available. Maya modules are mocked. One test starts a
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

Protocol 4 checks on synthetic scenes in Maya 2027:

- The real stdio client listed both tools and exercised a tracked sheet and replay,
  guarded key edit, matched A/B, Undo, ordered image sequence, tracked Python and WebM.
- The GUI bridge produced distinct perspective, front, side and top images, a cropped
  wireframe, skeleton, silhouettes, overlaid takes and projected trajectories with plant markers.
  Matched camera transform and shape names worked across takes.
- After multi-frame capture and WebM on a clean test scene, time, panel camera,
  selection, modified flag, shading mode and next Undo matched. One Undo reversed
  the preceding edit. A same-name replacement and a new scene both failed their guards.
- A timed-out script reported progress locally and its result was recovered without
  resubmission. A VP8 decoder verified 37 distinct 960 × 540 frames at 24 fps with
  matching timestamps. No video was uploaded.
- Separate Maya standalone checks covered world-space motion, rig inspection,
  snapshot invalidation, skin weights and direct ngSkinTools2 masks.

Additional 2.2 checks in Maya 2027 standalone on synthetic scenes:

- Repeated inspections reused the inventory. Pose, locks, enum edits, fps and
  bookmark changes were visible. Node insertion, deletion, rename, reparent,
  namespace rename, wiring changes, same-file reopen and new scene invalidated it.
- Upstream and downstream traces agreed across a multiplyDivide node. Separate
  checks covered unit conversion, fan-out, a cycle, indexed plugs and DAG instances.
- A separate real stdio client queried saved reports after standalone exited.
  Filtering and diffing two 120-control inventories isolated one lock change.

Still unverified: upgrading a live legacy bridge, simultaneous routing between
two live protocol-4 instances, production rigs, uncached simulations and other Maya versions.
