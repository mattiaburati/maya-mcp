"""Bounded plug-level Maya dependency paths, in data-flow order."""

import re
from itertools import pairwise

from .scene import select

_MAX_VISITS = 2048


def _root(om, target):
    node, dot, attribute = target.partition(".")
    selection = select(node)
    obj = selection.getDependNode(0)
    name = (selection.getDagPath(0).fullPathName() if obj.hasFn(om.MFn.kDagNode)
            else om.MFnDependencyNode(obj).name())
    if not dot:
        return obj, obj, name
    if not re.fullmatch(r"\w+(?:\[\d+\])?(?:\.\w+(?:\[\d+\])?)*", attribute):
        raise ValueError(f"Expected one exact plug: {target!r}")
    plugs = om.MSelectionList()
    try:
        plugs.add(target)
        plug = plugs.getPlug(0)
    except RuntimeError as error:
        raise ValueError(f"Missing plug: {target!r}") from error
    if plug.node() != obj or plug.isArray:
        raise ValueError(f"Specify a plug on the named node, including array indices: {target!r}")
    return plug, obj, name


def _plug_name(om, plug, root_node, root_name):
    node = plug.node()
    if node.hasFn(om.MFn.kDagNode):
        dag = om.MFnDagNode(node)
        name = root_name if node == root_node else dag.fullPathName()
        if plug.isElement and dag.isInstancedAttribute(plug.attribute()):
            paths = dag.getAllPaths()
            index = plug.logicalIndex()
            if not 0 <= index < len(paths):
                raise ValueError(f"No DAG instance {index} for {name}")
            name = paths[index].fullPathName()
    else:
        name = om.MFnDependencyNode(node).name()
    attr = plug.partialName(includeNonMandatoryIndices=True, includeInstancedIndices=True,
                            useLongNames=True)
    return f"{name}.{attr}"


def _paths(iterator, upstream, depth, truncated):
    visits = 0
    while not iterator.isDone():
        if visits >= _MAX_VISITS:
            truncated.append("visits")
            break
        visits += 1
        if not iterator.nodeDepth:
            # A node root starts with a null plug and then its connected plugs.
            iterator.next()
            continue

        # MPlugArray owns its elements. Keep it alive while using the plugs.
        path = iterator.getPlugPath()
        plugs = list(path) if upstream else list(reversed(path))
        # Maya's nodeDepth can undercount consecutive pass-through connections.
        # Inspect actual sources, including explicit unit conversion nodes.
        connected = [dst.sourceWithConversion() == src for src, dst in pairwise(plugs)]
        if sum(connected) > depth:
            iterator.prune()
            if "depth" not in truncated:
                truncated.append("depth")
        else:
            yield plugs, connected
        iterator.next()


def trace(target, *, direction="downstream", depth=4, types=(), limit=12):
    """Follow a node or plug across at most depth DG connections.

    types filters reached plugs by exact node type, retaining intervening paths.
    limit counts matching paths, including separate paths to the same plug.
    Wires and Maya-declared dependencies always run from source to destination.
    The latter can be conservative and do not prove a numeric effect.
    """
    if not isinstance(target, str) or not target:
        raise ValueError("Supply an exact node or plug name")
    if direction not in ("downstream", "upstream"):
        raise ValueError("direction must be upstream or downstream")
    if type(depth) is not int or not 1 <= depth <= 12:
        raise ValueError("depth must be an integer from 1 to 12")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    if isinstance(types, str):
        types = (types,)
    if not isinstance(types, (list, tuple)) or not all(isinstance(t, str) and t for t in types):
        raise ValueError("Expected Maya node type names")

    from maya.api import OpenMaya as om

    root, node, name = _root(om, target)
    label = _plug_name(om, root, node, name) if "." in target else name
    dg = om.MItDependencyGraph
    upstream = direction == "upstream"
    endpoint = 0 if upstream else -1
    iterator = dg(root, om.MFn.kInvalid, dg.kUpstream if upstream else dg.kDownstream,
                  dg.kBreadthFirst, dg.kPlugLevel)
    iterator.traversingOverWorldSpaceDependents = True
    matches, wires, affects = {}, {}, {}
    truncated = []
    emitted = 0
    for plugs, connected in _paths(iterator, upstream, depth, truncated):
        kind = om.MFnDependencyNode(plugs[endpoint].node()).typeName
        if types and kind not in types:
            continue
        if emitted >= limit:
            truncated.append("limit")
            break
        emitted += 1
        names = [_plug_name(om, p, node, name) for p in plugs]
        matches[names[endpoint]] = kind
        for edge, direct in zip(pairwise(names), connected):
            edges = wires if direct else affects
            edges[edge] = None
    return {"root": label, "direction": direction, "matches": matches,
            "wires": list(wires), "affects": list(affects), "truncated": truncated}
