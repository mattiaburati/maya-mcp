"""Evaluate explicit Maya seam paths on disposable, triangulated Blender meshes."""

import json
import sys
from array import array
from math import cos, isfinite, pi, sin, sqrt
from pathlib import Path

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_flow import Topology, audit
from maya_review.meshquery import MeshQuery


def seam_occlusion(mesh, topo, cuts):
    """Eight cosine-weighted rays per midpoint, averaged by world length."""
    if not cuts:
        return None
    vertices = [Vector(p) for p in mesh["p"]]
    corners = [topo.vertices[i] for i in mesh["tri"][1]]
    triangles = [corners[i:i+3] for i in range(0, len(corners), 3)]
    tree = BVHTree.FromPolygons(vertices, triangles, all_triangles=True)
    total = hits = 0.
    for e in cuts:
        p, q = (vertices[v] for v in e)
        n, m = (Vector(topo.normals[f]) for f in topo.faces[e])
        axis = (n + m).normalized()
        if not axis.length:
            raise ValueError(f"Opposed normals on seam {e}")
        origin = (p + q) * .5 + axis * (topo.length[e] * 1e-4)
        x = axis.orthogonal().normalized()
        y = axis.cross(x)
        for i in range(8):
            radius = sqrt((i + .5) / 8)
            angle = i * pi * (3 - sqrt(5))
            ray = axis * sqrt(1 - radius**2) + radius * (cos(angle)*x + sin(angle)*y)
            if tree.ray_cast(origin, ray)[0] is not None:
                hits += topo.length[e]
            total += topo.length[e]
    return hits / total


def unwrap(job):
    mesh = job["mesh"]
    if "plan" in job:
        if "paths" in job:
            raise ValueError("Specify either paths or plan")
        topo = MeshQuery(mesh)
        compiled = topo.plan(**job["plan"])
        if compiled["non_disk"]:
            return dict(name=mesh["name"], reject=["non_disk"], report=compiled)
        ids = topo.split(compiled["paths"])
    else:
        topo = Topology(mesh)
        ids = topo.split(job["paths"])
    method = job.get("method", "ANGLE_BASED")
    if method not in {"ANGLE_BASED", "CONFORMAL", "MINIMUM_STRETCH"}:
        raise ValueError(f"Unknown unwrap method {method}")
    points = [None] * (max(ids) + 1)
    for i, v in zip(ids, topo.vertices):
        points[i] = mesh["p"][v]
    tri = mesh["tri"][1]
    faces = [[ids[j] for j in tri[i:i + 3]] for i in range(0, len(tri), 3)]
    pad = job.get("margin", 0.006)
    tile = job["udim"]
    if not isinstance(tile, int) or tile < 1001 or not 0 < pad < 0.5:
        raise ValueError("Check UDIM and margin")
    ctx = bpy.context
    model = bpy.data.meshes.new("Candidate")
    model.from_pydata(points, [], faces)
    obj = bpy.data.objects.new("Candidate", model)
    ctx.collection.objects.link(obj)
    ctx.view_layer.objects.active = obj
    obj.select_set(True)
    model.uv_layers.new()
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    if "FINISHED" not in bpy.ops.uv.unwrap(method=method, fill_holes=False,
                                           correct_aspect=False, margin=pad):
        raise RuntimeError(f"Unwrap failed for {mesh['name']}")
    if "FINISHED" not in bpy.ops.uv.average_islands_scale():
        raise RuntimeError("Failed to normalize UV density")
    if "FINISHED" not in bpy.ops.uv.pack_islands(rotate=True, rotate_method="CARDINAL",
                            margin_method="FRACTION", margin=pad):
        raise RuntimeError("Failed to pack islands")
    bpy.ops.object.mode_set(mode="OBJECT")
    uv = [None] * len(points)
    layer = model.uv_layers.active.data
    for loop in model.loops:
        i = loop.vertex_index
        q = list(layer[loop.index].uv)
        if uv[i] is not None and uv[i] != q:
            raise ValueError(f"Unexpected UV split at candidate vertex {i}")
        uv[i] = q
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(model)

    candidate = dict(mesh, ids=[mesh["faces"][0], ids], uv=uv)
    measured = audit(candidate)
    if measured["collapsed"]:
        return dict(name=mesh["name"], reject=["collapsed"], report=measured)
    center = [(min(axis) + max(axis)) / 2 for axis in zip(*uv)]
    span = max(max(axis) - min(axis) for axis in zip(*uv))
    scale = (1 - 2 * pad) / span
    if "density" in job:
        density = job["density"]
        if not isfinite(density) or density <= 0:
            raise ValueError("Density must be positive")
        scale = min(scale, density / measured["density"])
    v, u = divmod(tile - 1001, 10)
    candidate["uv"] = [list(array("f", ((x - center[0]) * scale + u + .5,
                                       (y - center[1]) * scale + v + .5))) for x, y in uv]
    report = audit(candidate, per_face=job.get("per_face", False))
    if "plan" in job:
        report["occlusion"] = seam_occlusion(mesh, topo, compiled["paths"])
    reject = [key for key in ("turns", "collapsed", "flipped", "overlap_count") if report[key]]
    if report["tiles"] != [(u, v)]:
        reject.append("tiles")
    if "density" in job and report["density"] < density * (1 - 1e-5):
        reject.append("density")
    for key, threshold in job.get("limits", {}).items():
        if key not in {"max_area_ratio", "mean_stretch", "max_stretch"} or not (
                isfinite(threshold) and threshold >= 1):
            raise ValueError(f"Invalid distortion limit {key}={threshold}")
        if report[key] is None or report[key] > threshold:
            reject.append(key)
    return dict(name=mesh["name"], ids=candidate["ids"], uv=candidate["uv"],
                report=report, reject=reject)


if __name__ == "__main__":
    if not bpy.app.background:
        raise RuntimeError("Run in a separate Blender background process")
    source, output = sys.argv[sys.argv.index("--") + 1:]
    jobs = json.loads(Path(source).read_text(encoding="utf-8-sig"))
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.scene.tool_settings.use_uv_select_sync = True
    results = []
    for index, job in enumerate(jobs):
        result = unwrap(job)
        result["version"] = job.get("version", index)
        results.append(result)
    with open(output, "x", encoding="utf-8") as file:
        json.dump(results, file, allow_nan=False)
