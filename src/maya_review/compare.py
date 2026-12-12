"""Read-only, same-scene checks for transforms and skinCluster weights."""

import hashlib
import math
from array import array

from .artifacts import load_json, save_json
from .scene import identity, select, transform


def _summary(items):
    return {"count": len(items), "examples": items[:5]}


def _uuid(node):
    from maya.api import OpenMaya as om

    return om.MFnDependencyNode(node).uuid().asString()


def _transforms(nodes):
    result = {}
    for name in nodes:
        path = transform(name)
        result[path.fullPathName()] = {
            "uuid": _uuid(path.node()), "matrix": list(path.inclusiveMatrix()),
        }
    return result


def _mask_residues(skin, vertex_count):
    """Count layer/vertex pairs with nonzero weights under an explicit zero mask."""
    from maya import cmds

    if not cmds.pluginInfo("ngSkinTools2", query=True, loaded=True):
        raise RuntimeError("ngSkinTools2 must already be loaded to inspect masks")
    from ngSkinTools2.api import Layers, NamedPaintTarget

    layers = Layers(skin)
    if not layers.is_enabled():
        raise ValueError(f"No ngSkinTools layers attached to {skin}")
    count = 0
    examples = []
    for layer in layers.list():
        mask = layer.get_weights(NamedPaintTarget.MASK)
        if not mask:  # An unpainted mask does not exclude any vertices.
            continue
        if len(mask) != vertex_count:
            raise ValueError(f"Unexpected mask length for layer {layer.id}")
        outside = {i for i, value in enumerate(mask) if value == 0}
        if not outside:
            continue
        residue = set()
        for influence in layer.get_used_influences():
            weights = layer.get_weights(influence)
            if len(weights) != vertex_count:
                raise ValueError(f"Unexpected weight count for layer {layer.id}")
            residue.update(i for i in outside if weights[i] != 0)
        count += len(residue)
        if residue and len(examples) < 5:
            examples.append({
                "id": layer.id, "name": layer.name, "vertices": _summary(sorted(residue)),
            })
    return {"count": count, "examples": examples}


def _skin(name, layers):
    from maya.api import OpenMaya as om
    from maya.api import OpenMayaAnim as oma

    skin = oma.MFnSkinCluster(select(name).getDependNode(0))
    shape, = skin.getOutputGeometry()
    mesh = om.MFnMesh(shape)
    if mesh.isInstanced():
        raise ValueError("Expected a non-instanced skinned mesh")
    # Vertex count alone cannot detect reordered or reconnected faces.
    topology = hashlib.sha256()
    for indices in mesh.getVertices():
        topology.update(array("i", [len(indices)]))
        topology.update(array("i", indices))

    # Sparse rows keyed by UUID survive changes in influence order or logical indices.
    rows = [{} for _ in range(mesh.numVertices)]
    influences = {}
    for path in skin.influenceObjects():
        uid = _uuid(path.node())
        if uid in influences:
            raise ValueError(f"Duplicate influence UUID: {uid}")
        influences[uid] = path.fullPathName()
        affected, weights = skin.getPointsAffectedByInfluence(path)
        if not affected.length():
            continue
        geometry, component = affected.getComponent(0)
        if affected.length() != 1 or geometry.node() != shape:
            raise ValueError("Expected weights for a single mesh")
        vertices = om.MFnSingleIndexedComponent(component).getElements()
        if len(vertices) != len(weights):
            raise ValueError("Incomplete skinCluster weights")
        for vertex, weight in zip(vertices, weights):
            rows[vertex][uid] = weight
    data = {
        "name": skin.name(), "uuid": skin.uuid().asString(), "mesh": _uuid(shape),
        "topology": topology.hexdigest(), "influences": influences, "rows": rows,
    }
    if layers:
        data["mask_residues"] = _mask_residues(skin.name(), len(rows))
    return data


def snapshot(nodes=(), skin=None, layers=False):
    """Store world matrices and/or one skinned mesh. Pass the skinCluster node by name."""
    from maya import cmds

    if not isinstance(nodes, (tuple, list)) or not (nodes or skin) or (layers and not skin):
        raise ValueError("Supply a list of transforms or a skinCluster (required for layers)")
    data = {"scene": identity(), "frame": cmds.currentTime(query=True), "nodes": _transforms(nodes)}
    report = {"nodes": len(data["nodes"]), "frame": data["frame"]}
    if skin:
        state = _skin(skin, layers)
        data["skin"] = state
        report.update(vertices=len(state["rows"]), influences=len(state["influences"]))
        if layers:
            report["mask_residues"] = state["mask_residues"]
    return {"snapshot": save_json("snapshot", data), **report}


def _skin_diff(before, after, expected_vertices, tolerance):
    same_source = all(before[k] == after[k] for k in ("uuid", "mesh", "topology"))
    if not same_source or len(before["rows"]) != len(after["rows"]):
        raise ValueError("Skin, mesh or topology changed. Vertex indices cannot be compared")
    expected = None
    if expected_vertices is not None:
        expected = set()
        for i in expected_vertices:
            if type(i) is not int or not 0 <= i < len(after["rows"]):
                raise ValueError("Expected vertex indices must be integers within the mesh")
            expected.add(i)
    changed = []
    changed_ids = set()
    unnormalized = []
    peak = 0.0
    for i, (old, new) in enumerate(zip(before["rows"], after["rows"])):
        if abs(math.fsum(new.values()) - 1) > tolerance:
            unnormalized.append(i)
        changed_here = False
        for uid in old.keys() | new.keys():
            delta = abs(new.get(uid, 0) - old.get(uid, 0))
            if not math.isfinite(delta):
                raise ValueError(f"Invalid skin weight at vertex {i}")
            peak = max(peak, delta)
            if delta > tolerance:
                changed_ids.add(uid)
                changed_here = True
        if changed_here:
            changed.append(i)
    old_names, new_names = before["influences"], after["influences"]
    names = {**old_names, **new_names}
    report = {
        "changed_vertices": _summary(changed), "max_delta": peak,
        "changed_influences": _summary(sorted(names[i] for i in changed_ids)),
        "non_normalized": _summary(unnormalized),
    }
    if expected is not None:
        report["outside_expected"] = _summary([i for i in changed if i not in expected])
    added = new_names.keys() - old_names
    removed = old_names.keys() - new_names
    if added:
        report["added"] = _summary(sorted(new_names[i] for i in added))
    if removed:
        report["removed"] = _summary(sorted(old_names[i] for i in removed))
    if "mask_residues" in after:
        report["mask_residues"] = after["mask_residues"]
    return report


def diff(snapshot, expected_vertices=None, tolerance=1e-6):
    """Compare the snapshot with the current scene. An empty expected set forbids all weight changes."""
    from maya import cmds

    if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("Expected a finite nonnegative tolerance")
    before = load_json("snapshot", snapshot)
    if before["scene"] != identity() or before["frame"] != cmds.currentTime(query=True):
        raise ValueError("Comparison requires the original scene and frame")
    if expected_vertices is not None and "skin" not in before:
        raise ValueError("Vertex checks require a skin snapshot")
    current = _transforms(before["nodes"])
    changed = []
    for name, old in before["nodes"].items():
        new = current[name]
        if old["uuid"] != new["uuid"]:
            raise ValueError(f"Replaced node: {name}")
        if any(not math.isclose(a, b, rel_tol=0, abs_tol=tolerance)
               for a, b in zip(old["matrix"], new["matrix"])):
            changed.append(name)
    report = {"changed_nodes": _summary(changed)}
    if "skin" in before:
        skin = before["skin"]
        after = _skin(skin["name"], "mask_residues" in skin)
        report["skin"] = _skin_diff(skin, after, expected_vertices, tolerance)
    return report
