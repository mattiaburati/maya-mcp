# Scene, dependencies and result pages

Use Python inside `execute_python` for live information.

```python
from maya_review import scene, rig
result = scene.context()
# On a later request, using the confirmed scope
result = rig.inspect(["|Controls", "|root"], match="Wrist", save=True)
```

`context(limit=8)` reports file, frame, units, fps, up axis, layers, bookmark ranges and up to four recently inspected rig scopes. Reuse those paths in `rig.inspect` while the same Maya session is open. It automatically rebuilds after structural changes. Get a fresh guard before editing.

```python
from maya_review import dependencies
result = dependencies.trace("|Controls|Foot_CTRL.rotateX", types="joint", depth=6)
# Or trace the drivers of an exact input
result = dependencies.trace("|root|ankle.rotateX", direction="upstream")
```

- Use one node or exact plug, including required array indices. For compound connections use the connected plug or a node query.
- `wires` are actual connections. `affects` are dependencies reported by Maya and may be conservative. Both use source-to-destination order. Verify numerical impact separately.
- `types` filters matches by exact Maya node type, retaining intervening paths. Depth counts connections (default 4, max 12). Limit counts matching paths (default 12, max 50). Check `truncated` for depth, limit or visit budget. Reconverging paths may be merged by Maya.

## Local read

For large JSON responses use their `result_id`. To retain smaller values assign `result = results.save(data)` after importing `from maya_review import results`. Also usable are `job:<name>` for completed Python jobs and `rig:<report_id>` for saved inventories.

Call `execute_python` directly with a read request. No Maya call is made. These are historical data, including after a scene switch. For current state run a fresh inspection.

```json
{"read":"rig:REPORT_ID","args":{"path":["groups","control_candidates"],"match":"Wrist","fields":["incoming","locked"],"limit":3}}
```

Use literal object keys and zero-based list indices in `path`. Dots and bars inside names are literal. Match is a case-insensitive substring on object keys or projected array rows. Fields select properties of each row. Count is the unfiltered container size. Pass `next` as `offset` with the same options. Default 8 rows, maximum 50. Large rows show `omitted` lengths. Append the row key to the path to drill down. Text pages use character offsets.

```json
{"read":"rig:NEW_ID","args":{"compare":"rig:OLD_ID","path":["groups","joints"],"fields":["incoming"]}}
```

The same path and projection apply to both sides. Lists compare by index. Only changed rows appear. Missing before or after means added or removed. For skin weights and matrices use `compare.diff` with tolerance.
