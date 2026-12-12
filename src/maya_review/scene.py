"""Explicit preconditions for work based on an earlier scene inspection."""

import secrets

from . import artifacts

_generation = None
_callbacks = []
_structure_callbacks = []
_rigs = {}


def _invalidate(*_):
    _rigs.clear()


def _changed(*_):
    global _generation
    _invalidate()
    _generation = secrets.token_hex(8)


def identity():
    """A path or a node UUID alone cannot distinguish reopening the same file."""
    from maya.api import OpenMaya as om

    if not _callbacks:
        try:
            for event in (om.MSceneMessage.kAfterNew, om.MSceneMessage.kAfterOpen):
                _callbacks.append(om.MSceneMessage.addCallback(event, _changed))
        except Exception:
            stop()
            raise
        _changed()
    return _generation


def _watch_structure():
    """Subscribe only on the first rig scan. Never inspect a node mid-edit."""
    from maya.api import OpenMaya as om

    identity()
    add = _structure_callbacks.append
    try:
        add(om.MDagMessage.addAllDagChangesCallback(_invalidate))
        add(om.MDGMessage.addConnectionCallback(_invalidate))
        add(om.MNodeMessage.addNameChangedCallback(om.MObject.kNullObj, _invalidate))
        # A namespace rename need not emit a node rename.
        add(om.MSceneMessage.addNamespaceRenamedCallback(_invalidate))
        for name in ("Undo", "Redo"):
            add(om.MEventMessage.addEventCallback(name, _invalidate))
        for event in (om.MSceneMessage.kAfterImport, om.MSceneMessage.kAfterLoadReference,
                      om.MSceneMessage.kAfterUnloadReference, om.MSceneMessage.kAfterRemoveReference,
                      om.MSceneMessage.kAfterImportReference):
            add(om.MSceneMessage.addCallback(event, _invalidate))
    except Exception:
        om.MMessage.removeCallbacks(_structure_callbacks)
        _structure_callbacks.clear()
        raise


def stop():
    _invalidate()
    if _callbacks or _structure_callbacks:
        from maya.api import OpenMaya as om

        om.MMessage.removeCallbacks(_callbacks + _structure_callbacks)
        _callbacks.clear()
        _structure_callbacks.clear()


def rig_structure(roots, scan):
    """Keep up to four recently inspected subtrees in this Maya process."""
    if not _structure_callbacks:
        _watch_structure()
    key = tuple(roots)
    if key in _rigs:
        _rigs[key] = _rigs.pop(key)
        return _rigs[key]
    structure = scan()
    if len(_rigs) >= 4:
        del _rigs[next(iter(_rigs))]
    _rigs[key] = structure
    return structure


def context(limit=8):
    """Recall recent rig scopes and fetch changing scene settings on demand."""
    from maya import cmds
    from maya.api import OpenMaya as om

    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer between 1 and 50")
    layers = cmds.ls(type="animLayer") or []
    bookmarks = []
    if "timeSliderBookmark" in cmds.allNodeTypes():
        for node in cmds.ls(type="timeSliderBookmark") or []:
            bookmarks.append([cmds.getAttr(node + ".name"), cmds.getAttr(node + ".timeRangeStart"),
                              cmds.getAttr(node + ".timeRangeStop")])
        bookmarks.sort(key=lambda item: item[1])
    return {
        "scene": identity(), "file": cmds.file(query=True, sceneName=True),
        "frame": cmds.currentTime(query=True), "up": cmds.upAxis(query=True, axis=True),
        "linear": cmds.currentUnit(query=True, linear=True),
        "angular": cmds.currentUnit(query=True, angle=True),
        "fps": om.MTime(1, om.MTime.kSeconds).asUnits(om.MTime.uiUnit()),
        "rigs": [list(scope) for scope in reversed(_rigs)],
        "layers": layers[:limit], "layer_count": len(layers),
        "bookmarks": bookmarks[:limit], "bookmark_count": len(bookmarks),
    }


def select(name):
    from maya.api import OpenMaya as om

    if not isinstance(name, str) or not name or any(c in name for c in ".*?[] "):
        raise ValueError(f"Expected an exact node name: {name!r}")
    selection = om.MSelectionList()
    try:
        selection.add(name)
    except RuntimeError as error:
        raise ValueError(f"Missing or ambiguous node: {name!r}") from error
    if selection.length() != 1:
        raise ValueError(f"Expected one node: {name!r}")
    return selection


def transform(name):
    from maya.api import OpenMaya as om

    selection = select(name)
    if not selection.getDependNode(0).hasFn(om.MFn.kTransform):
        raise ValueError(f"Not a transform or joint: {name!r}")
    return selection.getDagPath(0)


def _node_ids(nodes):
    from maya.api import OpenMaya as om

    if isinstance(nodes, str):
        raise TypeError("Pass a list of exact node names")
    checked = {}
    for name in nodes:
        node = select(name).getDependNode(0)
        checked[name] = om.MFnDependencyNode(node).uuid().asString()
    return checked


def guard(nodes=()):
    """Keep long DAG paths and UUIDs local. Only the guard key needs to be echoed."""
    return artifacts.save_json("guard", {"scene": identity(), "nodes": _node_ids(nodes)})


def check(key):
    expected = artifacts.load_json("guard", key)
    if expected["scene"] != identity():
        raise ValueError("Scene changed. Inspect it again before editing.")
    if _node_ids(expected["nodes"]) != expected["nodes"]:
        raise ValueError("Target node identity changed. Inspect it again before editing.")
