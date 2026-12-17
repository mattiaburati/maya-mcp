"""Read-only pose inspection and kinematic plausibility audit for Maya rigs."""

import math

from . import motion, rig
from .scene import transform

_TRS = (
    "translateX", "translateY", "translateZ",
    "rotateX", "rotateY", "rotateZ",
    "scaleX", "scaleY", "scaleZ",
)
_ROTATE = ("rotateX", "rotateY", "rotateZ")
_ROTATE_ORDERS = ("xyz", "yzx", "zxy", "xzy", "yxz", "zyx")
_LIMIT_TOL = 1e-3
_BONE_ALIGN = 0.85


def _vec_sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vec_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vec_cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _axes_from_matrix(matrix):
    axes = []
    for offset in (0, 4, 8):
        row = matrix[offset:offset + 3]
        length = math.hypot(*row)
        axes.append([round(x / length, 5) for x in row] if length else None)
    return axes


def _gimbal_angle(rotate, order):
    """Return (middle_axis_name, effective_angle_in_0_90) for an Euler rotation."""
    order = (order or "xyz").lower()
    if order not in _ROTATE_ORDERS:
        return None, 0.0
    middle = order[1]
    angle = rotate["xyz".index(middle)]
    return "rotate" + middle.upper(), abs(math.remainder(angle, 180.0))


def _bone_axis(world_pos, child_pos, world_axes):
    """Identify local axis aligned with a unique child bone direction, if clear."""
    direction = _vec_sub(child_pos, world_pos)
    length = math.hypot(*direction)
    if length <= 1e-6:
        return None
    unit = tuple(c / length for c in direction)
    best = None
    for axis_name, axis_vec in zip("xyz", world_axes):
        if axis_vec is None:
            continue
        dot = _vec_dot(unit, axis_vec)
        score = abs(dot)
        if best is None or score > best[0]:
            best = (score, axis_name, "+" if dot >= 0 else "-")
    if best is None or best[0] < _BONE_ALIGN:
        return None
    score, axis_name, sign = best
    return {
        "twist_axis": "rotate" + axis_name.upper(),
        "direction": sign + axis_name,
        "alignment": round(score, 4),
        "swing_axes": ["rotate" + a.upper() for a in "xyz" if a != axis_name],
    }


def _primary_child(cmds, path):
    """Return a single unambiguous child transform/joint for bone-axis inference."""
    children = cmds.listRelatives(path, children=True, type="transform", fullPath=True) or []
    candidates = []
    joints = []
    for child in children:
        kind = cmds.nodeType(child)
        if kind.endswith("Constraint"):
            continue
        if kind == "joint":
            joints.append(child)
        else:
            candidates.append(child)
    if len(joints) == 1:
        return joints[0]
    if not joints and len(candidates) == 1:
        return candidates[0]
    return None


def _is_manual_or_keyed(cmds, plug):
    """True if a channel has no incoming driver other than animation curves."""
    sources = cmds.listConnections(plug, source=True, destination=False) or []
    return all(cmds.nodeType(src).startswith("animCurve") for src in sources)


def _world_matrix(cmds, path, frame=None):
    if frame is None:
        return tuple(cmds.xform(path, query=True, worldSpace=True, matrix=True))
    import maya.api.OpenMaya as om

    dag = transform(path)
    unit = om.MTime.uiUnit()
    context = om.MDGContext(om.MTime(frame, unit))
    array = om.MFnDependencyNode(dag.node()).findPlug("worldMatrix", False)
    plug = array.elementByLogicalIndex(dag.instanceNumber())
    return tuple(om.MFnMatrixData(plug.asMObject(context)).matrix())


def _node_meta(cmds, name, angle_unit, frame=None):
    """Gather rig metadata for one transform without mutating the scene."""
    path = transform(name).fullPathName()
    kind = cmds.nodeType(path)
    matrix = _world_matrix(cmds, path, frame=frame)
    axes = {
        "order": cmds.getAttr(path + ".rotateOrder", asString=True),
        "world_xyz": _axes_from_matrix(matrix),
    }
    locked = cmds.listAttr(path, locked=True) or []
    locked_set = set(locked)
    keyable = [a for a in (cmds.listAttr(path, keyable=True) or []) if a not in locked_set]
    limits = rig._limits(cmds, path)
    if angle_unit == "rad":
        for ch in _ROTATE:
            if ch in limits:
                low, high = limits[ch]
                limits[ch] = [
                    round(math.degrees(low), 5) if low is not None else None,
                    round(math.degrees(high), 5) if high is not None else None,
                ]
    custom = cmds.listAttr(path, userDefined=True) or []
    attr_limits = rig._attr_limits(cmds, path, custom) if custom else {}
    world_pos = matrix[12:15]
    child = _primary_child(cmds, path)
    bone = None
    if child is not None:
        child_pos = _world_matrix(cmds, child, frame=frame)[12:15]
        bone = _bone_axis(world_pos, child_pos, axes["world_xyz"])
    manual_non_keyable = []
    keyable_set = set(keyable)
    for ch in _TRS:
        if ch not in keyable_set and ch not in locked_set and _is_manual_or_keyed(cmds, path + "." + ch):
            manual_non_keyable.append(ch)
    meta = {
        "path": path,
        "type": kind,
        "axes": axes,
        "keyable": keyable,
        "locked": locked,
        "limits": limits,
        "attr_limits": attr_limits,
        "bone": bone,
        "manual_non_keyable": manual_non_keyable,
    }
    if kind == "joint":
        orient = rig._nonzero_triple(cmds, path + ".jointOrient")
        if orient:
            meta["joint_orient"] = orient
        pref = rig._nonzero_triple(cmds, path + ".preferredAngle")
        if pref:
            meta["preferred_angle"] = pref
    return meta


def sample_local(nodes, frames):
    """Evaluate local TRS channels in scene linear units and degrees without scrubbing time."""
    import maya.api.OpenMaya as om

    unit = om.MTime.uiUnit()
    linear_unit = om.MDistance.uiUnit()
    plugs = {}
    for name in nodes:
        dep = om.MFnDependencyNode(transform(name).node())
        plugs[name] = {ch: dep.findPlug(ch, False) for ch in _TRS}

    tracks = {name: [] for name in nodes}
    for frame in frames:
        context = om.MDGContext(om.MTime(frame, unit))
        for name, node_plugs in plugs.items():
            sample = {}
            for ch, plug in node_plugs.items():
                value = plug.asDouble(context)
                if not math.isfinite(value):
                    raise ValueError(f"Invalid local channel {name}.{ch} at frame {frame}")
                if ch.startswith("rotate"):
                    value = math.degrees(value)
                elif ch.startswith("translate"):
                    value = om.MDistance(value, om.MDistance.kCentimeters).asUnits(linear_unit)
                sample[ch] = value
            tracks[name].append(sample)
    return tracks


def _check_bounds(value, bounds):
    low, high = bounds
    if low is not None and value < low - _LIMIT_TOL:
        return low - value
    if high is not None and value > high + _LIMIT_TOL:
        return value - high
    return 0.0


def _merge_limits(native, extra):
    merged = {ch: list(bounds) for ch, bounds in native.items()}
    for ch, bounds in (extra or {}).items():
        if ch not in merged:
            merged[ch] = list(bounds)
            continue
        low = merged[ch][0]
        high = merged[ch][1]
        if bounds[0] is not None:
            low = bounds[0] if low is None else max(low, bounds[0])
        if bounds[1] is not None:
            high = bounds[1] if high is None else min(high, bounds[1])
        merged[ch] = [low, high]
    return merged


def _audit_node(frames, samples, meta, extra_limits, gimbal_deg, flip_deg, rotation_deg, twist_deg):
    issues = {}
    limits = _merge_limits(meta["limits"], extra_limits)
    order = meta["axes"]["order"]
    twist_axis = meta["bone"]["twist_axis"] if meta["bone"] else None

    violations = {}
    worst_gimbal = None
    gimbal_count = 0
    flips = []
    worst_rot = None
    worst_twist = None
    non_keyable = {}
    first_sample = samples[0]

    for idx, (frame, sample) in enumerate(zip(frames, samples)):
        rot = (sample["rotateX"], sample["rotateY"], sample["rotateZ"])

        for ch, bounds in limits.items():
            val = sample[ch]
            excess = _check_bounds(val, bounds)
            if excess > 0:
                prev = violations.get(ch)
                if prev is None:
                    violations[ch] = {"worst": [frame, round(val, 4)], "limits": bounds,
                                      "excess": excess, "frames": 1}
                else:
                    prev["frames"] += 1
                    if excess > prev["excess"]:
                        prev["worst"] = [frame, round(val, 4)]
                        prev["excess"] = excess

        for ch in meta["manual_non_keyable"]:
            val = sample[ch]
            if ch.startswith("translate"):
                # Joints and unzeroed transforms legitimately carry rest bone offsets.
                delta = abs(val - first_sample[ch])
            else:
                default = 1.0 if ch.startswith("scale") else 0.0
                delta = abs(val - default)
            if delta > _LIMIT_TOL:
                prev = non_keyable.get(ch)
                if prev is None or delta > prev[2]:
                    non_keyable[ch] = (frame, round(val, 4), delta)

        mid_axis, g_angle = _gimbal_angle(rot, order)
        if mid_axis is not None and g_angle >= gimbal_deg:
            gimbal_count += 1
            if worst_gimbal is None or g_angle > worst_gimbal[2]:
                worst_gimbal = (frame, mid_axis, g_angle)

        for axis_name, angle in zip(_ROTATE, rot):
            if abs(angle) >= rotation_deg:
                if worst_rot is None or abs(angle) > abs(worst_rot[2]):
                    worst_rot = (frame, axis_name, angle)

        if twist_axis is not None:
            t_val = sample[twist_axis]
            if abs(t_val) >= twist_deg:
                if worst_twist is None or abs(t_val) > abs(worst_twist[2]):
                    worst_twist = (frame, twist_axis, t_val)

        if idx > 0:
            prev_sample = samples[idx - 1]
            for ch in _ROTATE:
                delta = sample[ch] - prev_sample[ch]
                if abs(delta) >= flip_deg:
                    flips.append([frame, ch, round(delta, 4)])

    if violations:
        issues["limit_violations"] = {
            ch: {"worst": data["worst"], "limits": data["limits"], "frames": data["frames"]}
            for ch, data in violations.items()
        }
    if non_keyable:
        issues["non_keyable_edits"] = {
            ch: [frame, val] for ch, (frame, val, _) in non_keyable.items()
        }
    if worst_gimbal is not None:
        issues["gimbal_risk"] = {
            "order": order, "axis": worst_gimbal[1],
            "worst": [worst_gimbal[0], round(worst_gimbal[2], 4)],
            "frames": gimbal_count,
        }
    if flips:
        issues["euler_flips"] = flips[:8]
        if len(flips) > 8:
            issues["euler_flips_omitted"] = len(flips) - 8
    if worst_rot is not None:
        issues["high_rotation"] = {
            "axis": worst_rot[1], "worst": [worst_rot[0], round(worst_rot[2], 4)],
        }
    if worst_twist is not None:
        issues["high_twist"] = {
            "axis": worst_twist[1], "worst": [worst_twist[0], round(worst_twist[2], 4)],
        }
    return issues


def _audit_triple(chain, frames, tracks, min_bend_deg, stretch_pct):
    a_name, b_name, c_name = chain
    report = {"nodes": list(chain)}
    issues = {}
    base_len = None
    worst_straight = None
    straight_count = 0
    worst_stretch = None
    prev_normal = None
    pole_flips = []

    for frame, (pa, _), (pb, _), (pc, _) in zip(frames, tracks[a_name], tracks[b_name], tracks[c_name]):
        v1 = _vec_sub(pb, pa)
        v2 = _vec_sub(pc, pb)
        l1 = math.hypot(*v1)
        l2 = math.hypot(*v2)
        if l1 <= 1e-6 or l2 <= 1e-6:
            issues["collapsed_segment"] = [frame, round(l1, 6), round(l2, 6)]
            continue
        total = l1 + l2
        if base_len is None:
            base_len = total
        elif len(frames) > 1:
            pct = 100.0 * (total / base_len - 1.0)
            if abs(pct) > stretch_pct:
                if worst_stretch is None or abs(pct) > abs(worst_stretch[1]):
                    worst_stretch = [frame, round(pct, 4)]

        cos_bend = max(-1.0, min(1.0, _vec_dot(v1, v2) / (l1 * l2)))
        bend_deg = math.degrees(math.acos(cos_bend))
        if bend_deg < min_bend_deg:
            straight_count += 1
            if worst_straight is None or bend_deg < worst_straight[1]:
                worst_straight = [frame, round(bend_deg, 4)]
        else:
            normal = _vec_cross(v1, v2)
            n_len = math.hypot(*normal)
            if n_len > 1e-6:
                unit_n = tuple(c / n_len for c in normal)
                if prev_normal is not None:
                    dot_n = max(-1.0, min(1.0, _vec_dot(prev_normal, unit_n)))
                    if dot_n < 0.0:
                        pole_flips.append([frame, round(math.degrees(math.acos(dot_n)), 2)])
                prev_normal = unit_n

    if worst_straight is not None:
        issues["straight_lock"] = {"min_bend_deg": worst_straight, "frames": straight_count}
    if worst_stretch is not None:
        issues["stretch_pct"] = worst_stretch
    if pole_flips:
        issues["pole_flips"] = pole_flips[:8]
        if len(pole_flips) > 8:
            issues["pole_flips_omitted"] = len(pole_flips) - 8
    if issues:
        report["issues"] = issues
        return report
    return None


def _validate_nodes(nodes):
    if not isinstance(nodes, (list, tuple)) or not nodes:
        raise ValueError("Supply a non-empty list of transforms")
    if not all(isinstance(n, str) and n for n in nodes) or len(set(nodes)) != len(nodes):
        raise ValueError("Supply unique transform names in nodes")


def _validate_limits(limits, nodes):
    if limits is None:
        return {}
    if not isinstance(limits, dict):
        raise TypeError("limits must be a dict mapping node names to channel bounds")
    tracked = set(nodes)
    valid = set(_TRS)
    cleaned = {}
    for node, spec in limits.items():
        if node not in tracked:
            raise ValueError(f"limits references untracked node: {node}")
        if not isinstance(spec, dict):
            raise TypeError(f"Expected a channel dict in limits for {node}")
        node_bounds = {}
        for ch, bounds in spec.items():
            if ch not in valid:
                raise ValueError(f"Unknown TRS channel in limits: {ch}")
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                raise ValueError(f"Expected [min, max] bounds for {node}.{ch}")
            low, high = bounds
            for v in (low, high):
                if v is not None and (type(v) not in (int, float) or not math.isfinite(v)):
                    raise ValueError(f"Bounds must be finite numbers or None for {node}.{ch}")
            if low is not None and high is not None and low > high:
                raise ValueError(f"Invalid bounds (min > max) for {node}.{ch}")
            node_bounds[ch] = [low, high]
        cleaned[node] = node_bounds
    return cleaned


def _validate_positive(name, value, upper=None):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    if upper is not None and value >= upper:
        raise ValueError(f"{name} must be less than {upper}")


def inspect(nodes, *, frame=None, gimbal_deg=75.0, rotation_deg=120.0, twist_deg=75.0):
    """Inspect control/joint axes, keyable channels, limits and immediate pose flags."""
    from maya import cmds

    _validate_nodes(nodes)
    if frame is not None and type(frame) is not int:
        raise ValueError("frame must be an integer or None")
    _validate_positive("gimbal_deg", gimbal_deg, upper=90.0)
    _validate_positive("rotation_deg", rotation_deg)
    _validate_positive("twist_deg", twist_deg)

    target_frame = cmds.currentTime(query=True) if frame is None else frame
    angle_unit = cmds.currentUnit(query=True, angle=True)
    metas = {name: _node_meta(cmds, name, angle_unit, frame=frame) for name in nodes}
    tracks = sample_local(nodes, [target_frame])
    controls = {}
    for name in nodes:
        meta = metas[name]
        sample = tracks[name][0]
        order = meta["axes"]["order"]
        entry = {
            "path": meta["path"],
            "type": meta["type"],
            "rotate_order": order,
            "gimbal_axis": "rotate" + order[1].upper() if order.lower() in _ROTATE_ORDERS else None,
            "world_axes": {a: v for a, v in zip("xyz", meta["axes"]["world_xyz"])},
            "translate": [round(sample[c], 4) for c in _TRS[:3]],
            "rotate": [round(sample[c], 4) for c in _TRS[3:6]],
            "scale": [round(sample[c], 4) for c in _TRS[6:9]],
            "keyable": meta["keyable"],
        }
        if meta["locked"]:
            entry["locked"] = meta["locked"]
        if meta["limits"]:
            entry["limits"] = meta["limits"]
        if meta["attr_limits"]:
            entry["attr_limits"] = meta["attr_limits"]
        if meta["bone"]:
            entry["bone_axis"] = meta["bone"]
        if "joint_orient" in meta:
            entry["joint_orient"] = meta["joint_orient"]
        if "preferred_angle" in meta:
            entry["preferred_angle"] = meta["preferred_angle"]
        warnings = _audit_node([target_frame], [sample], meta, None,
                               gimbal_deg, 180.0, rotation_deg, twist_deg)
        if warnings:
            entry["warnings"] = warnings
        controls[name] = entry
    return {"frame": target_frame, "controls": controls}


def audit(nodes, start=None, end=None, *, chains=(), limits=None,
          gimbal_deg=75.0, flip_deg=150.0, rotation_deg=120.0, twist_deg=75.0,
          min_bend_deg=5.0, stretch_pct=1.0):
    """Audit a single pose or inclusive frame range for limits, twist, gimbal, flips and IK pop.

    chains accepts 3+ node limb chains such as [["Shoulder", "Elbow", "Wrist"]] to check
    straight-lock / hyperextension, stretch and hinge/pole-vector flips.
    limits maps node names in nodes to {channel: [min_or_None, max_or_None]}.
    """
    from maya import cmds

    _validate_nodes(nodes)
    if start is None and end is not None:
        raise ValueError("Supply start when end is specified")
    if start is not None and type(start) is not int:
        raise ValueError("start must be an integer frame")
    if end is not None and (type(end) is not int or end < start):
        raise ValueError("end must be an integer frame >= start")
    _validate_positive("gimbal_deg", gimbal_deg, upper=90.0)
    _validate_positive("flip_deg", flip_deg)
    _validate_positive("rotation_deg", rotation_deg)
    _validate_positive("twist_deg", twist_deg)
    _validate_positive("min_bend_deg", min_bend_deg, upper=90.0)
    _validate_positive("stretch_pct", stretch_pct)
    extra_limits = _validate_limits(limits, nodes)

    for chain in chains:
        if not isinstance(chain, (list, tuple)) or len(chain) < 3 or not all(
                isinstance(n, str) and n for n in chain):
            raise ValueError(f"Expected a limb chain of at least three transform names: {chain}")

    if start is None:
        frames = [cmds.currentTime(query=True)]
    elif end is None or end == start:
        frames = [start]
    else:
        frames = list(range(start, end + 1))

    chain_nodes = list(dict.fromkeys(n for chain in chains for n in chain))
    if (len(nodes) + len(chain_nodes)) * len(frames) > 50_000:
        raise ValueError("Split the request into at most 50,000 node-frame samples")

    angle_unit = cmds.currentUnit(query=True, angle=True)
    metas = {name: _node_meta(cmds, name, angle_unit) for name in nodes}
    local_tracks = sample_local(nodes, frames)
    flagged = {}
    for name in nodes:
        issues = _audit_node(
            frames, local_tracks[name], metas[name], extra_limits.get(name),
            gimbal_deg, flip_deg, rotation_deg, twist_deg,
        )
        if issues:
            flagged[name] = issues

    chain_issues = []
    if chains:
        _, _, world_tracks = motion.sample_world(chain_nodes, frames)
        for chain in chains:
            for i in range(len(chain) - 2):
                triple = chain[i:i + 3]
                found = _audit_triple(triple, frames, world_tracks, min_bend_deg, stretch_pct)
                if found is not None:
                    chain_issues.append(found)

    report = {
        "range": [frames[0], frames[-1]],
        "checked_nodes": len(nodes),
        "clean_nodes": len(nodes) - len(flagged),
        "flagged_nodes": flagged,
    }
    if chains:
        report["flagged_chains"] = chain_issues
    report["ok_pose"] = not flagged and not chain_issues
    return report
