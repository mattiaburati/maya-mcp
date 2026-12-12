# Focused Maya analysis

Use these imports inside `execute_python`. Substitute verified DAG paths and IDs. A guard checks the scene generation and node UUIDs immediately before execution. Acquire during the original inspection. A mismatch requires fresh inspection.

```python
from maya_review import rig, scene
result = {"guard": scene.guard(["|Body", "|root"]),
          "rig": rig.inspect(["|Controls", "|root"], save=True)}
```

`rig.read(report_id, match="wrist", limit=3)` filters the saved scan by short name, including switch plugs. Re-scan after edits or frame changes. Names, axes and direct connections are clues. Verify actual motion before assuming mirrored axes, deformation roles or switch semantics.

```python
from maya_review import motion
result = motion.analyze(
    ["Toe", "COG", "Chest", "Head"], 0, 48, loop=True,
    plants={"Toe": [[0, 6], [35, 48]]}, ground_cm=0,
    chains=[["COG", "Chest", "Head"]], follow=[["Chest", "Head"]])
```

- Use at least three integer frames and at most 50,000 node-frame samples. Extrema are [frame, value]. Speeds use the arrival frame, acceleration the middle frame. Inspect adjacent frames before interpreting peaks.
- Use contact markers. Transform origins can differ from soles. Ground gaps are signed along scene up or explicit `up="z"`. For in-place cycles, `travel_cm=[0,0,120]` adds total linear travel to horizontal contact drift only.
- Loop assumes a repeated endpoint. Compare both pose and velocity. Chain stretch uses the first sample. Peak lag is null on ties. Use `samples=True` only for local XYZ + quaternion processing. Time contexts may differ from uncached simulation playback.

```python
from maya_review import compare
result = compare.snapshot(nodes=["|root"], skin="Body_skinCluster", layers=True)
```

After an authorized edit call `compare.diff(snapshot, expected_vertices=[1,2], tolerance=1e-6)` at the original frame. Supply nodes, one mesh skinCluster or both. An empty vertex list flags every change above tolerance. Checks use world matrix elements (translation in cm), stored weights, influence UUIDs and topology. Optional `layers=True` requires loaded ngSkinTools2 and attached layers. It counts layer/vertex pairs with nonzero influence weights under exactly zero direct masks. Inspect inherited masks and effective deformation separately. No automatic cleanup.

For long scripts supply a unique `job` and call `progress(done, total)` in the script. Keep the final result compact.
