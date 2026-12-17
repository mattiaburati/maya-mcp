"""Read-only rig inventory. Names are clues, not a contract for editing a rig."""

import math
import re

from .artifacts import load_json, save_json
from .scene import identity, rig_structure, transform

_CONTROL = re.compile(r"(?:^|_)(ctrl|ctl|control)(?:_|$)", re.IGNORECASE)
_SIDE = re.compile(r"(?<![a-z0-9])(left|right|l|r)(?![a-z0-9])", re.IGNORECASE)
_OPPOSITE = {"left": "right", "right": "left", "l": "r", "r": "l"}
_PAIRS = {"control_candidates": "control_pairs", "joints": "joint_pairs"}
_LIMIT_CHANNELS = (
    ("tx", "etx", "translateX"), ("ty", "ety", "translateY"), ("tz", "etz", "translateZ"),
    ("rx", "erx", "rotateX"), ("ry", "ery", "rotateY"), ("rz", "erz", "rotateZ"),
    ("sx", "esx", "scaleX"), ("sy", "esy", "scaleY"), ("sz", "esz", "scaleZ"),
)


def _peer(path):
    """Require the opposite token in the same hierarchy, preserving namespaces."""
    def swap(match):
        side = match.group()
        other = _OPPOSITE[side.lower()]
        if side.isupper():
            return other.upper()
        return other.capitalize() if side.istitle() else other

    parts = []
    for part in path.split("|"):
        namespace, colon, name = part.rpartition(":")
        parts.append(namespace + colon + _SIDE.sub(swap, name))
    return "|".join(parts)


def _axes(cmds, path):
    # Normalize rows independently. Preserve signs and shear, report collapsed axes as unknown.
    matrix = cmds.xform(path, query=True, worldSpace=True, matrix=True)
    axes = []
    for offset in (0, 4, 8):
        row = matrix[offset:offset + 3]
        length = math.hypot(*row)
        axes.append([round(x / length, 5) for x in row] if length else None)
    return {"order": cmds.getAttr(path + ".rotateOrder", asString=True), "world_xyz": axes}


def _limits(cmds, path):
    limits = {}
    for flag, enable, name in _LIMIT_CHANNELS:
        enabled = cmds.transformLimits(path, query=True, **{enable: True})
        if not isinstance(enabled, (list, tuple)) or len(enabled) != 2 or not any(enabled):
            continue
        bounds = cmds.transformLimits(path, query=True, **{flag: True})
        limits[name] = [
            round(bounds[0], 5) if enabled[0] else None,
            round(bounds[1], 5) if enabled[1] else None,
        ]
    return limits


def _attr_limits(cmds, path, attrs):
    ranges = {}
    for attr in attrs:
        low = high = None
        if cmds.attributeQuery(attr, node=path, minExists=True) is True:
            low = round(cmds.attributeQuery(attr, node=path, minimum=True)[0], 5)
        elif cmds.attributeQuery(attr, node=path, softMinExists=True) is True:
            low = round(cmds.attributeQuery(attr, node=path, softMin=True)[0], 5)
        if cmds.attributeQuery(attr, node=path, maxExists=True) is True:
            high = round(cmds.attributeQuery(attr, node=path, maximum=True)[0], 5)
        elif cmds.attributeQuery(attr, node=path, softMaxExists=True) is True:
            high = round(cmds.attributeQuery(attr, node=path, softMax=True)[0], 5)
        if low is not None or high is not None:
            ranges[attr] = [low, high]
    return ranges


def _nonzero_triple(cmds, plug):
    value = cmds.getAttr(plug)
    if isinstance(value, (list, tuple)) and value and isinstance(value[0], (list, tuple)):
        vec = [round(v, 5) for v in value[0]]
        if any(abs(v) > 1e-5 for v in vec):
            return vec
    return None


def _control_evidence(path, markers, tagged):
    clues = []
    if path in markers:
        clues.append("curve_or_locator")
    if _CONTROL.search(path.rsplit("|", 1)[1].rsplit(":", 1)[-1]):
        clues.append("name")
    if path in tagged:
        clues.append("controller_tag")
    return clues


def _incoming(cmds, path):
    plugs = cmds.listConnections(path, source=True, destination=False, connections=True,
                                 plugs=True, fullNodeName=True) or []
    return {dst.split(".", 1)[1]: src for dst, src in zip(plugs[::2], plugs[1::2])}


def _switches(cmds, path, attributes):
    for attr in attributes:
        name = attr.replace("_", "").lower()
        if not any(token in name for token in ("ikfk", "fkik", "ikblend", "fkblend")):
            continue
        plug = path + "." + attr
        kind = cmds.getAttr(plug, type=True)
        info = {"type": kind}
        if kind in ("enum", "bool", "byte", "short", "long", "double", "float"):
            info["value"] = cmds.getAttr(plug)
        if kind == "enum":
            info["enum"] = cmds.attributeQuery(attr, node=path, listEnum=True)
        info["drives"] = cmds.listConnections(plug, source=False, destination=True,
                                               plugs=True, fullNodeName=True) or []
        yield plug, info


def _constraint(cmds, path):
    sources = _incoming(cmds, path)
    targets = {src.split(".", 1)[0] for dst, src in sources.items()
               if dst.startswith("target[") and not dst.endswith(".targetWeight")}
    driven = cmds.listConnections(path, source=False, destination=True, type="transform",
                                  fullNodeName=True) or []
    return {"type": cmds.nodeType(path), "targets": sorted(targets),
            "driven": sorted(set(driven) - {path})}


def _skins(cmds, roots, joints):
    skins = set()
    if joints:
        skins.update(cmds.listConnections(list(joints), type="skinCluster",
                                          source=False, destination=True) or [])
    shapes = cmds.ls(roots, dag=True, shapes=True, noIntermediate=True, long=True) or []
    if shapes:
        history = cmds.listHistory(shapes, pruneDagObjects=True) or []
        if history:
            skins.update(cmds.ls(history, type="skinCluster") or [])
    details = {}
    for skin in sorted(skins):
        geometry = cmds.skinCluster(skin, query=True, geometry=True) or []
        influences = cmds.skinCluster(skin, query=True, influence=True) or []
        details[skin] = {"geometry": cmds.ls(geometry, long=True) if geometry else [],
                         "influence_count": len(influences), "influences": influences}
    return details


def _layers(cmds, nodes):
    layers = {}
    for layer in cmds.ls(type="animLayer") or []:
        plugs = cmds.animLayer(layer, query=True, attribute=True) or []
        if not plugs:
            continue
        affected = [plug for plug in cmds.ls(plugs, long=True) or []
                    if plug.split(".", 1)[0] in nodes]
        if affected:
            layers[layer] = {"plugs": affected, "weight": cmds.getAttr(layer + ".weight"),
                             "mute": cmds.getAttr(layer + ".mute"),
                             "solo": cmds.getAttr(layer + ".solo")}
    return layers


def _structure(cmds, roots):
    paths = sorted(set(cmds.ls(roots, dag=True, long=True, type="transform") or []))
    constraints = set(cmds.ls(roots, dag=True, long=True, type="constraint") or [])
    constraints.update(cmds.listConnections(paths, type="constraint", fullNodeName=True) or [])
    kinds = {path: cmds.nodeType(path) for path in paths if path not in constraints}
    tagged = {path for path, kind in kinds.items() if kind not in ("joint", "ikHandle")
              and cmds.listConnections(path, type="controller", source=False, destination=True)}
    return {
        "paths": set(paths), "kinds": kinds, "tagged": tagged, "constraints": sorted(constraints),
        "peers": {path: _peer(path) for path in kinds},
    }


def _scan(cmds, roots, match, limit, save):
    structure = rig_structure(roots, lambda: _structure(cmds, roots))
    # A shape can become intermediate without any DAG or connection edit.
    curves = cmds.ls(roots, dag=True, long=True, noIntermediate=True, type=["nurbsCurve", "locator"])
    markers = {shape.rsplit("|", 1)[0] for shape in curves or []}
    groups = {name: {} for name in ("control_candidates", "joints", "ik_handles",
                                    "switch_candidates", "constraints", "other_transforms")}
    for path, kind in structure["kinds"].items():
        attrs = cmds.listAttr(path, userDefined=True) or []
        info = {}
        if kind == "joint":
            group = "joints"
        elif kind == "ikHandle":
            group = "ik_handles"
        else:
            evidence = _control_evidence(path, markers, structure["tagged"])
            group = "control_candidates" if evidence else "other_transforms"
            if evidence:
                info["evidence"] = evidence
        if attrs:
            info["custom"] = attrs
        groups[group][path] = info
        switches = attrs + ["ikBlend"] if kind == "ikHandle" else attrs
        groups["switch_candidates"].update(_switches(cmds, path, switches))

    for group in _PAIRS:
        for path, info in groups[group].items():
            peer = structure["peers"][path]
            if peer != path and peer in groups[group]:
                info["name_peer"] = peer
    groups["constraints"] = {path: {} for path in structure["constraints"]}
    # A saved report captures the full pose. Interactive queries evaluate only
    # the details that will actually be returned to the model.
    for group, records in groups.items():
        if group == "switch_candidates":
            continue
        paths = records if save else _matching(records, match)[:limit]
        for path in paths:
            if group == "constraints":
                records[path] = _constraint(cmds, path)
                continue
            info = records[path]
            if "name_peer" in info:
                info["axes"] = _axes(cmds, path)
            locked = cmds.listAttr(path, locked=True)
            if locked:
                info["locked"] = locked
            drivers = _incoming(cmds, path)
            if drivers:
                info["incoming"] = drivers

    groups["skins"] = _skins(cmds, roots, groups["joints"])
    groups["layers"] = _layers(cmds, structure["paths"])
    return groups


def _matching(records, match):
    if match is None:
        return []
    term = match.casefold()
    return [k for k in records if term in k.rsplit("|", 1)[-1].casefold()]


def _brief(record):
    details = {}
    for attr, value in record.items():
        if isinstance(value, (list, dict)) and len(value) > 8:
            details[attr + "_omitted"] = len(value) - 8
            value = value[:8] if isinstance(value, list) else dict(list(value.items())[:8])
        details[attr] = value
    return details


def _view(report, match, limit):
    result = {key: report[key] for key in ("scene", "frame", "roots")}
    result["counts"] = {}
    for group, records in report["groups"].items():
        result["counts"][group] = len(records)
        if group in _PAIRS:
            result["counts"][_PAIRS[group]] = sum("name_peer" in r for r in records.values()) // 2
        if not records:
            continue
        if match is None:
            result[group] = list(records)[:limit]
            continue
        selected = _matching(records, match)
        if not selected:
            continue
        result[group] = {key: _brief(records[key]) for key in selected[:limit]}
        if len(selected) > limit:
            result[group + "_omitted"] = len(selected) - limit
    result["note"] = ("Use match for details. Name pairs and current world axes do not verify "
                      "mirrored rotation. Only direct connections are inspected.")
    return result


def _validate(match, limit):
    if match is not None and (not isinstance(match, str) or not match.strip()):
        raise ValueError("match must be a non-empty substring")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer between 1 and 20")


def inspect(roots, *, match=None, limit=3, save=False):
    """Scan explicit transform subtrees. Use match to show channel details by short name."""
    from maya import cmds

    _validate(match, limit)
    if type(save) is not bool:
        raise TypeError("save must be a boolean")
    if not isinstance(roots, (list, tuple)) or not roots:
        raise ValueError("Provide a non-empty list of rig roots")
    paths = list(dict.fromkeys(transform(root).fullPathName() for root in roots))
    report = {"scene": identity(), "frame": cmds.currentTime(query=True),
              "roots": paths, "groups": _scan(cmds, paths, match, limit, save)}
    view = _view(report, match, limit)
    if save:
        view["report_id"] = save_json("rig", report)
    return view


def read(report_id, *, match=None, limit=3):
    """Read an explicit snapshot. Run inspect again after scene edits or pose changes."""
    _validate(match, limit)
    report = load_json("rig", report_id)
    if report["scene"] != identity():
        raise ValueError("Rig report belongs to another scene. Run inspect again.")
    result = _view(report, match, limit)
    result["snapshot"] = "May be stale after edits or frame changes. Run inspect to refresh."
    return result
