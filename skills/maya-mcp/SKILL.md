---
name: maya-mcp
description: Inspect, edit or review live Maya scenes via MayaMCP. Skip general Maya advice.
---

# MayaMCP

Discover both tools once. On ambiguity ask by scene name/path from `maya_instances`, then pin `maya_pid`. Never switch by focus. Report unavailable instances or `registry_issues`. Don't restart without permission.

`execute_python` runs on Maya's main thread with fresh globals and dict `args`. Batch queries. Assign compact JSON `result`. Use `scene.context()` for recent rigs, `dependencies.trace` for drivers, local `read` for result IDs. Import from `maya_review`.

Inspect exact controls, locks and drivers. Obtain `scene.guard(nodes)` during inspection. Pass its key as `guard` with `undo_chunk=true` on edits. Preserve time, selection and context. No implicit save, overwrite, unlock, disconnection, rollback or retry. Undo excludes files and some API changes.

Check `isError` and `ok`. Errors may leave partial edits. `script_completed` means serialization failed after execution. Timeout only stops waiting. Track long calls with a unique `job`. Poll with `job` alone. Inspect before further edits.

Verify by readback and targeted `capture_viewport`. Start with a range sheet, measure motion, then inspect peaks. Separate visual and numeric evidence.

Load examples as needed for [queries](references/queries.md), [captures](references/capture.md), [analysis](references/analysis.md) or [posing](references/posing.md).
