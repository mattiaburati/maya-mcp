"""Offline orthographic checker and area distortion, in Maya world axes."""
import json
import sys
from math import floor, isfinite
from pathlib import Path

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import barycentric_transform, intersect_point_line

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_flow import Topology, audit


def preview(mesh, direction, size, checks):
    if not isinstance(size, int) or size <= 0 or not isfinite(checks) or checks <= 0:
        raise ValueError("Expected a positive integer size and positive checker frequency")
    topo = Topology(mesh)
    report = audit(mesh, per_face=True)
    ids = mesh["ids"][1]
    points = [Vector(p) for p in mesh["p"]]
    uv = [Vector((*pair, 0)) for pair in mesh["uv"]]
    offsets = mesh["tri"][1]
    corners = [offsets[i:i+3] for i in range(0, len(offsets), 3)]
    tris = [[topo.vertices[i] for i in t] for t in corners]
    faces = [f for f, n in enumerate(mesh["tri"][0]) for _ in range(n)]
    tree = BVHTree.FromPolygons(points, tris, all_triangles=True)
    by_face = [[] for _ in report["faces"]]
    owner = [f for f, n in enumerate(mesh["faces"][0]) for _ in range(n)]
    for e in topo.seams(ids):
        for i, _ in topo.sides[e]:
            by_face[owner[i]].append(tuple(points[v] for v in e))

    eye = Vector(direction)
    if len(eye) != 3 or not all(map(isfinite, eye)) or not eye.length:
        raise ValueError("Provide a nonzero direction from object to viewer")
    eye.normalize()
    up = Vector((0, 1, 0)) if abs(eye.y) < .99 else Vector((0, 0, -1))
    right = up.cross(eye).normalized()
    up = eye.cross(right)
    bounds = [[p.dot(axis) for p in points] for axis in (right, up, eye)]
    step = max(max(row)-min(row) for row in bounds[:2]) * 1.08 / size
    origin = eye * (max(bounds[2]) + step)
    for axis, row in zip((right, up), bounds):
        origin += axis * ((max(row)+min(row) - (size-1)*step) / 2)
    pixels = []
    for y in range(size):
        checker, heat = [], []
        for x in range(size):
            hit, normal, index, _ = tree.ray_cast(origin + x*step*right + y*step*up, -eye)
            if hit is None:
                checker.extend((.045, .055, .075, 1))
                heat.extend((.045, .055, .075, 1))
                continue
            face = faces[index]
            coord = barycentric_transform(hit, *(points[v] for v in tris[index]),
                                          *(uv[ids[i]] for i in corners[index]))
            shade = .4 + .6*abs(normal.dot(eye))
            grey = (.83 if (floor(coord.x*checks) + floor(coord.y*checks)) % 2 else .22) * shade
            color = (grey, grey, grey, 1)
            for a, b in by_face[face]:
                closest, t = intersect_point_line(hit, a, b)
                if 0 <= t <= 1 and (hit-closest).length <= step*1.6:
                    color = (1, .02, .08, 1)
                    break
            checker.extend(color)
            ratio = report["faces"][face]["area_ratio"]
            value = min(1., ratio-1) if ratio else 1.
            heat.extend((shade*min(1., 2*value), shade*min(1., 2-2*value), .08, 1))
        pixels.extend(checker)
        pixels.extend(heat)
    image = bpy.data.images.new("UV review", width=size*2, height=size)
    image.pixels.foreach_set(pixels)
    return image


if __name__ == "__main__":
    if not bpy.app.background:
        raise RuntimeError("Run in a separate Blender background process")
    source, output = sys.argv[sys.argv.index("--") + 1:]
    job = json.loads(Path(source).read_text(encoding="utf-8-sig"))
    target = Path(output).resolve()
    if target.exists() or target.suffix.lower() != ".png":
        raise ValueError("Specify a new PNG path")
    image = preview(job["mesh"], job["direction"], job.get("size", 512), job.get("checks", 32))
    image.filepath_raw = str(target)
    image.file_format = "PNG"
    image.save()
