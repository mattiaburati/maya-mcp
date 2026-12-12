"""Frame-based measurements on evaluated world transforms, in cm, degrees and seconds."""

import math
from itertools import pairwise

from .scene import transform


def sample_world(nodes, frames):
    """Evaluate world positions and orientations without changing timeline time."""
    import maya.api.OpenMaya as om
    from maya import cmds

    unit = om.MTime.uiUnit()
    fps = om.MTime(1, om.MTime.kSeconds).asUnits(unit)
    plugs = {}
    for name in nodes:
        path = transform(name)
        array = om.MFnDependencyNode(path.node()).findPlug("worldMatrix", False)
        plugs[name] = array.elementByLogicalIndex(path.instanceNumber())

    # A time context evaluates the plug without scrubbing the user's timeline.
    tracks = {name: [] for name in nodes}
    for frame in frames:
        context = om.MDGContext(om.MTime(frame, unit))
        for name, plug in plugs.items():
            matrix = om.MFnMatrixData(plug.asMObject(context)).matrix()
            values = tuple(matrix)
            if not all(map(math.isfinite, values)):
                raise ValueError(f"Invalid world transform for {name} at frame {frame}")
            world = om.MTransformationMatrix(matrix)
            # Maya can clamp a zero scale to 1e-12, so isSingular() alone misses it.
            if any(abs(s) <= om.MMatrix.kTolerance for s in world.scale(om.MSpace.kTransform)):
                raise ValueError(f"Collapsed world axis for {name} at frame {frame}")
            tracks[name].append((values[12:15], world.rotation(asQuaternion=True)))
    return fps, cmds.upAxis(query=True, axis=True), tracks


def _turn(before, after):
    # Maya uses post-multiplication. Use the shortest world-space rotation, even
    # across an Euler wrap or a change in quaternion sign.
    axis, radians = (before.inverse() * after).asAxisAngle()
    return tuple(axis * math.degrees(math.remainder(radians, math.tau)))


def _extreme(values, first, choose=max):
    value = choose(values)
    return [first + values.index(value), round(value, 6)]


def _motion(track, start, fps, loop):
    positions, rotations = zip(*track)
    steps = [tuple(y - x for x, y in zip(a, b)) for a, b in pairwise(positions)]
    speeds = [math.hypot(*v) * fps for v in steps]
    acceleration = [math.dist(a, b) * fps ** 2 for a, b in pairwise(steps)]
    turns = [_turn(a, b) for a, b in pairwise(rotations)]
    report = {
        "arc_cm": round(sum(speeds) / fps, 6),
        "chord_cm": round(math.dist(positions[0], positions[-1]), 6),
        "peak_cm_s": _extreme(speeds, start + 1),
        "peak_cm_s2": _extreme(acceleration, start + 1),
        "peak_deg_s": _extreme([math.hypot(*v) * fps for v in turns], start + 1),
    }
    if loop:
        report["loop"] = {
            "cm": report["chord_cm"],
            "deg": round(math.hypot(*_turn(rotations[0], rotations[-1])), 6),
            "cm_s": round(math.dist(steps[0], steps[-1]) * fps, 6),
            "deg_s": round(math.dist(turns[0], turns[-1]) * fps, 6),
        }
    return report, speeds


def _contact(track, start, first, last, axis, travel, ground):
    points = [p for p, _ in track[first - start:last - start + 1]]
    horizontal = [i for i in range(3) if i != axis]
    drift = [
        math.hypot(*(p[i] - points[0][i] + travel[i] * t / (len(track) - 1) for i in horizontal))
        for t, p in enumerate(points)
    ]
    report = {"range": [first, last], "drift_cm": _extreme(drift, first)}
    if ground is not None:
        gaps = [p[axis] - ground for p in points]
        report["min_gap_cm"] = _extreme(gaps, first, min)
        report["max_gap_cm"] = _extreme(gaps, first)
    return report


def _stretch(chain, tracks, start):
    lengths = [
        sum(math.dist(a[0], b[0]) for a, b in pairwise(poses))
        for poses in zip(*(tracks[name] for name in chain))
    ]
    if not lengths[0]:
        raise ValueError(f"Chain has zero length at frame {start}: {chain}")
    changes = [100 * (length / lengths[0] - 1) for length in lengths]
    return {"nodes": chain, "base_cm": round(lengths[0], 6),
            "min_pct": _extreme(changes, start, min), "max_pct": _extreme(changes, start)}


def validate_plants(plants, nodes, start, end):
    for name, windows in plants.items():
        if name not in nodes or not windows:
            raise ValueError(f"Expected plant windows for a tracked node: {name}")
        for first, last in windows:
            if type(first) is not int or type(last) is not int or not start <= first <= last <= end:
                raise ValueError(f"Invalid plant window for {name}: {first}, {last}")


def analyze(nodes, start, end, *, loop=False, plants=None, ground_cm=None, up=None,
            travel_cm=None, chains=(), follow=(), samples=False):
    """Measure an inclusive range. Extrema are [frame, value]. No rig conventions assumed.

    plants maps a node to inclusive [first, last] windows. travel_cm adds the total
    linear world displacement of an in-place clip to horizontal drift only.
    Each chain or follow pair references names in nodes. Loop assumes a repeated
    endpoint. samples adds [x,y,z,qx,qy,qz,qw] per frame for offline analysis.
    """
    if type(start) is not int or type(end) is not int or end - start < 2:
        raise ValueError("Expected at least three consecutive integer frames")
    if not isinstance(nodes, (list, tuple)) or not nodes:
        raise ValueError("Supply a non-empty list of transforms")
    if not all(isinstance(n, str) and n for n in nodes) or len(set(nodes)) != len(nodes):
        raise ValueError("Supply unique transform names in nodes")
    if type(samples) is not bool or type(loop) is not bool:
        raise TypeError("loop and samples must be booleans")
    if len(nodes) * (end - start + 1) > 50_000:
        raise ValueError("Split the request into at most 50,000 node-frame samples")
    plants = {} if plants is None else plants
    if not plants and (ground_cm is not None or travel_cm is not None):
        raise ValueError("Ground and travel require explicit plant windows")
    if up is not None and up not in ("x", "y", "z"):
        raise ValueError("up must be x, y or z")
    if ground_cm is not None and not math.isfinite(ground_cm):
        raise ValueError("ground_cm must be a finite height")
    validate_plants(plants, nodes, start, end)
    tracked = set(nodes)
    for chain in chains:
        if not isinstance(chain, (list, tuple)) or len(chain) < 2 or not tracked.issuperset(chain):
            raise ValueError(f"Expected a chain of tracked nodes: {chain}")
    for pair in follow:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not tracked.issuperset(pair):
            raise ValueError(f"Expected a pair of tracked nodes: {pair}")

    fps, scene_up, tracks = sample_world(nodes, range(start, end + 1))
    axis = "xyz".index(up or scene_up)
    travel = (0, 0, 0) if travel_cm is None else travel_cm
    if len(travel) != 3 or travel[axis] or not all(map(math.isfinite, travel)):
        raise ValueError("travel_cm must be a horizontal XYZ vector")
    report = {"range": [start, end], "fps": fps, "nodes": {}}
    peaks = {}
    for name, track in tracks.items():
        summary, speeds = _motion(track, start, fps, loop)
        if name in plants:
            summary["plants"] = [_contact(track, start, a, b, axis, travel, ground_cm)
                                 for a, b in plants[name]]
        if samples:
            summary["samples"] = [[*p, *q] for p, q in track]
        report["nodes"][name] = summary
        if follow:
            fastest = max(speeds)
            count = sum(math.isclose(v, fastest, abs_tol=1e-6) for v in speeds)
            peaks[name] = summary["peak_cm_s"][0] if count == 1 else None
    if chains:
        report["chains"] = [_stretch(chain, tracks, start) for chain in chains]
    if follow:
        report["follow"] = []
        for a, b in follow:
            lag = None if peaks[a] is None or peaks[b] is None else peaks[b] - peaks[a]
            report["follow"].append({"nodes": [a, b], "peak_lag_frames": lag})
    return report
