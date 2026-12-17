# Mesh queries and UV trials

This is an adaptation of [MeshQuery, appendices A.2 and A.6](https://arxiv.org/html/2610.02507v1).
Use a consistently wound, manifold surface without polygon holes. Indices start at zero.
An edge is a pair of original vertex indices, never a Maya edge ID.
Only snapshot collection needs Maya. These tools leave the scene untouched.

## Inspect

Run via MayaMCP `execute_python` with a full mesh shape DAG path and UV set.
For external Python, add the checkout's `src` directory to the import path.

```python
from maya_review.uv_flow import audit, snapshot
from maya_review.meshquery import MeshQuery

mesh = snapshot(shape_path, uv_set)
q = MeshQuery(mesh)
result = q.loops(limit=12)
```

Rows include a seed, endpoints, world bounds, length and peak fold angle.
Filter by `faces=[...]` or `min_angle=30` in degrees. Seeds match the filter,
but the full row may extend outside it. Check short and hidden rows too.
Inspect a neighborhood with `q.inspect_face(f)`. Use `q.loop(*seed)` for the
whole row or `q.trace(a, b)` to continue in one direction. For complete UV sets
use `audit(mesh)` and `q.seams(mesh["ids"][1])` to establish the baseline.

## Plan

Example for a capped cylinder. Identify both lists of cap faces and one
longitudinal edge on the hidden side from the actual mesh.

```python
spec = dict(regions=[bottom_faces, top_faces], loops=[seed])
check = q.plan(**spec)
result = dict(non_disk=check["non_disk"], turns=check["turns"], charts=check["charts"][:10])
```

- `regions` cuts internal borders of face sets. `loops` traces both directions.
  `paths` takes ordered lists of adjacent vertices. Repeat the first vertex to
  close a ring. Include existing cuts you want to retain.
- `routes=[dict(start=a, end=b, crease=2, turn=1, avoid=[[u,v]])]` runs Dijkstra
  on interior edges. Increase crease to favor folds and turn to penalize bends.
- `remove` excludes exact pairs from the union. To revise an existing plan,
  start with `paths=check["paths"]` and apply just the changes.
- `non_disk` identifies one face per chart with no boundary or Euler characteristic
  other than one. This is a conservative filter. For an intentional annulus,
  explicitly evaluate verified `paths` instead of `plan` and document why.

## Solve offline

Write a JSON list of jobs. Keep each version's input and use a new output file.
Density is optional in UV units per Maya internal world unit. Margin is a tile
fraction. The limits below are examples.

```python
jobs = [dict(mesh=mesh, plan=spec, version="back-01", method="CONFORMAL",
             udim=tile, density=target_density, margin=padding,
             limits=dict(max_area_ratio=2.0, mean_stretch=1.5))]
```

From this skill folder with Blender 5.2 on PATH, run [the solver](scripts/blender_unwrap.py)
in a separate background process. If the skill was copied outside this repository,
set `MAYAMCP_SRC` to the checkout's absolute `src` path for that process.

```text
blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python scripts/blender_unwrap.py -- input.json candidates.json
```

The solver uses Maya triangulation, normalizes island scale and packs the result.
Methods are `ANGLE_BASED` (default), `CONFORMAL` and `MINIMUM_STRETCH`.
Results follow input order. Check `version`, `name`, `reject` and `report` before
reading `ids` or `uv`. Early rejections omit both. A density rejection means
packing reduced the requested scale. Revisit padding and packing first.

## Local feedback

- Use `f = chart["worst"]["face"]` in each solved `report["charts"]` entry,
  then `q.inspect_face(f)` and `q.loops(faces=[f])`. Request `per_face=True`
  in the job or audit for all faces. Check `worst_area_face` separately.
- `max_area_ratio` is the peak symmetric UV/3D area ratio normalized across
  the atlas without clipping. Stretch is the Jacobian singular-value ratio,
  averaged by 3D area. One is ideal for both. Metrics differ from the paper.
- `occlusion` uses eight rays per seam midpoint weighted by length. Zero means
  exposed, one fully hidden and null no internal cuts. Only this mesh is sampled.
- `turns` lists adjacent cuts at regular quad vertices. Check branches visually.
  `overlap_count` counts triangle pairs sharing positive area. `flipped`,
  `collapsed` and `worst_triangle` use Maya triangle indices.
- Check every tile against other assets. For integer tile coordinates (U,V),
  UDIM = 1001 + U + 10 × V with U from 0 to 9 and V nonnegative.

## Preview and transfer

Run the same Blender command with [blender_preview.py](scripts/blender_preview.py),
a single JSON object as input and a new PNG path as output.

```python
trial = dict(mesh, ids=candidate["ids"], uv=candidate["uv"])
view = dict(mesh=trial, direction=[1, 1, 1], size=512, checks=32)
```

Use the original mesh for a complete baseline. Direction points from object to
viewer in Maya world axes. Compare identical views and the opposite side.
Left shows the checker and red cuts. Right shows area distortion from green (1)
through yellow (1.5) to red (2 or more).

Before transfer recheck identity, set, geometry and corner order. Use a guarded,
undoable Maya operation compatible with the object's history. Transfer only
the UV coordinates and assignments (face counts and per-corner indices in
`ids`). Never reimport the triangulated solver mesh. Audit a fresh snapshot.
