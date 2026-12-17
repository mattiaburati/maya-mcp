---
name: maya-uv
description: Create, redo or review UVs in Maya. Use for seam design, MeshQuery, UV shells, unwraps, texel density, UDIMs and optional Blender solves.
---

# Maya UVs

Keep paintable surfaces continuous. Among comparable layouts, prefer fewer,
shorter seams in places the viewer rarely sees. Respond in the user's language.

## Establish scope

- Use maya-mcp for live work. Keep reviews read-only. Before editing, identify
  the exact shapes, UV sets, assigned tiles, instances, history and locks.
- Freeze the target list before changing selection or visibility. Protect
  approved assets and modeler references, even when they are visible.
- Inspect comparable authored UVs for seam placement, density, orientation
  and padding. Preserve the initial data for comparison.
- Work one object at a time. Preserve visibility unless asked to hide completed
  pieces, then hide only after verification.

## Design the cuts

1. Inspect the part from multiple sides, including underneath. Identify openings,
   poles, quad rows, folds, thickness and repeated parts. Use existing borders.
   Prefer backs, interior surfaces, undercuts and real joins.
2. Follow the opposite edge through regular interior four-quad vertices. Avoid
   stair steps, zigzags and switching rows. At poles, choose deliberately where
   to continue or stop. Inspect branches visually.
3. Start with a hidden longitudinal seam on a tube. Keep the front of a panel
   intact and release compression on the returns. Try continuous strips for
   repeated folds. Check edge correspondence before mirroring a plan.
4. Test stitching whole runs. Move the path before adding cuts. Justify each
   extra slit by overlap, visible stretch or density loss. Watch for single-face
   fragments. Count cut edges and lengths too, since a slit can stay in one shell.

## Iterate with MeshQuery

Use the [query and solver guide](tools.md). The agent identifies semantic regions
and chooses the cuts. The helpers compute paths and measure the result.

1. Query rows and creases on the snapshot. Record a named minimal plan and its
   rationale. Verify the proposed edges on the actual shape.
2. Check topology before solving. Open a closed strip along a hidden row or use
   a natural join on a closed surface. Avoid unnecessary fragmentation.
3. Try Conformal on rigid shapes and Minimum Stretch or Angle Based on organic
   surfaces. Inspect rejection reasons, local peaks, the checker and area map.
4. Change one variable at a time. Compare paths with fixed solver, scale and tile.
   Hold paths fixed when comparing solvers. Keep the best valid version. If none
   passes, report the remaining issues and leave the scene untouched.

## Verify and transfer

- Test on disposable copies. Preserve Maya vertex, face and face-corner order.
  Match world-space density, orientation and padding at the target resolution.
  Preserve assigned UDIMs. When asked for one tile per object, use free tiles
  without moving reference objects. Try repacking before changing scale.
- Reject missing, collapsed, inverted, overlapping or out-of-tile UVs. Aim for
  zero turns on regular quads. Inspect seams and checker from matching views,
  including edges and recesses. Check both average distortion and local peaks.
- Transfer only the requested UV set. Keep objects separate and preserve mesh
  geometry, normals, materials, transforms, other sets and history. Read back the
  actual UVs and repeat the checks. Report residual defects and scale exceptions.
