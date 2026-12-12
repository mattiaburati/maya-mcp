"""Bounded offscreen playblasts. Composition and image encoding stay outside Maya."""

from contextlib import ExitStack
from itertools import product
from pathlib import Path

from . import artifacts, scene


def plan(mode, frames, start, end, views, current):
    if not 1 <= views <= 4:
        raise ValueError("Choose one to four cameras")
    if (start is None) != (end is None):
        raise ValueError("Supply both start_frame and end_frame")
    if start is not None:
        if frames is not None or type(start) is not int or type(end) is not int or end < start:
            raise ValueError("Use one ordered integer range or explicit frames")
        if mode == "animation":
            if views != 1 or end - start >= 600:
                raise ValueError("Animation requires one camera and at most 600 frames")
            return mode, [start, end]
        count = end - start + 1
        samples = min(12, 24 // views)
        if mode != "sequence" and count > samples:
            frames = [start + round(i * (end - start) / (samples - 1)) for i in range(samples)]
        elif count <= 12:
            frames = list(range(start, end + 1))
        else:
            raise ValueError("Request at most 12 consecutive images per sequence")
    elif mode == "animation":
        raise ValueError("Animation requires start_frame and end_frame")
    elif frames is None:
        frames = [current]
    elif not frames or any(type(f) is not int for f in frames) or sorted(set(frames)) != frames:
        raise ValueError("frames must be distinct increasing integers")
    mode = mode or ("frame" if views * len(frames) == 1 else "contact_sheet")
    if mode not in {"frame", "sequence", "contact_sheet"}:
        raise ValueError(f"Unknown mode: {mode}")
    limit = {"frame": 1, "sequence": 12, "contact_sheet": 24}[mode]
    if views * len(frames) > limit:
        raise ValueError(f"{mode} allows up to {limit} images total across at most four cameras")
    return mode, frames


def _camera(cmds, name):
    if not isinstance(name, str) or not cmds.objExists(name):
        raise ValueError(f"Camera does not exist: {name!r}")
    if cmds.nodeType(name) == "camera":
        return scene.select(name).getDagPath(0).fullPathName()
    shapes = cmds.listRelatives(name, shapes=True, type="camera", fullPath=True) or []
    if len(shapes) != 1:
        raise ValueError(f"Expected one camera under {name!r}")
    return shapes[0]


def _preset(cmds, panel, name, stack):
    display = {
        "grid": False, "selectionHiliteDisplay": False, "manipulators": False,
        "nurbsCurves": False, "locators": False, "ikHandles": False,
        "joints": name == "skeleton", "polymeshes": name != "skeleton",
        "nurbsSurfaces": name != "skeleton", "wireframeOnShaded": False,
        "displayAppearance": "wireframe" if name == "wireframe" else "smoothShaded",
    }
    if name == "silhouette":
        display.update(displayLights="none", displayTextures=False)
    elif name not in ("mesh", "skeleton", "wireframe"):
        raise ValueError(f"Unknown preset: {name}")
    old = {flag: cmds.modelEditor(panel, query=True, **{flag: True}) for flag in display}
    stack.callback(cmds.modelEditor, panel, edit=True, **old)
    cmds.modelEditor(panel, edit=True, **display)


def _sample(om, camera, aspect, tracks, focus):
    """Project world-space points into normalized playblast coordinates, Y down."""
    fn = om.MFnCamera(camera)
    view = camera.inclusiveMatrixInverse()
    left, right, bottom, top = fn.getViewingFrustum(aspect, True, True, True)
    near = fn.nearClippingPlane
    ortho = fn.isOrtho()

    def project(point):
        p = point * view
        if not ortho and p.z >= -near:
            return None
        scale = 1 if ortho else -near / p.z
        return [(p.x * scale - left) / (right - left), (top - p.y * scale) / (top - bottom)]

    signature = [*view, left, right, bottom, top, near, ortho]
    points = [[project(om.MPoint(*pos)) for pos, _ in track] for track in tracks.values()]
    bounds = []
    for path in focus:
        box = om.MFnDagNode(path).boundingBox
        matrix = path.inclusiveMatrix()
        for corner in product(*[(box.min[i], box.max[i]) for i in range(3)]):
            projected = project(om.MPoint(*corner) * matrix)
            if projected is not None:
                bounds.append(projected)
    return {"view": [round(x, 8) for x in signature], "points": points, "bounds": bounds}


def _tracks(names, times):
    if not names:
        return {}
    from .motion import sample_world

    # Keep the arcs between sparse sheet poses. Sample once and project into
    # each captured camera pose, including when the camera itself moves.
    if times[-1] - times[0] >= 600:
        raise ValueError("Request a shorter trail (600 frames maximum)")
    frames = times if len(times) == 1 else range(times[0], times[-1] + 1)
    _, _, tracks = sample_world(names, frames)
    return tracks


def _image(cmds, target, frame, options):
    cmds.playblast(completeFilename=str(target), frame=frame, format="image",
                   compression="jpg", **options)
    if not target.is_file():
        raise RuntimeError(f"No viewport image at frame {frame}")


def _restore_time(cmds, original, folder, options):
    if cmds.currentTime(query=True) == original:
        return
    # currentTime marks even a clean scene modified. Maya's playblast time
    # evaluation does not. Never clear the modified flag to hide a change.
    restore = folder / "restore.jpg"
    try:
        if not cmds.file(query=True, modified=True):
            _image(cmds, restore, original, {**options, "widthHeight": (64, 64)})
    finally:
        if cmds.currentTime(query=True) != original:
            cmds.currentTime(original)
        restore.unlink(missing_ok=True)


def _movie(cmds, om, folder, frames, options, progress):
    start, end = frames
    movie = folder / "clip.webm"

    def entering_frame(time, _):
        frame = int(time.asUnits(om.MTime.uiUnit()))
        if start <= frame <= end:
            progress(frame - start, end - start + 1)

    callback = om.MDGMessage.addTimeChangeCallback(entering_frame) if progress else None
    try:
        cmds.playblast(filename=str(movie), format="webm", compression="vp8",
                       startTime=start, endTime=end, partialSave=False, **options)
    finally:
        if callback is not None:
            om.MMessage.removeCallback(callback)
    with movie.open("rb") as stream:
        if stream.read(4) != bytes.fromhex("1a45dfa3"):
            raise ValueError("Maya did not produce a WebM file")


def capture_viewport(path, panel=None, width=960, height=540, camera=None, mode=None,
                     frames=None, start_frame=None, end_frame=None, preset=None,
                     trails=None, focus=None, plants=None, progress=None):
    from maya import cmds

    for size in (width, height):
        if type(size) is not int or not 64 <= size <= 2048 or size % 4:
            raise ValueError("Dimensions must be multiples of 4 between 64 and 2048")
    panel = panel if panel is not None else cmds.getPanel(withFocus=True)
    if panel not in (cmds.getPanel(type="modelPanel") or []):
        raise ValueError("Specify a model panel from cmds.getPanel(type='modelPanel')")
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    original = cmds.currentTime(query=True)
    previous = cmds.modelPanel(panel, query=True, camera=True)
    cameras = camera if isinstance(camera, list) else [camera or previous]
    mode, times = plan(mode, frames, start_frame, end_frame, len(cameras), original)
    simple = mode == "frame" and times == [original] and not (trails or focus or progress)
    if mode == "animation" and (trails or focus):
        raise ValueError("Trails and cropping require image output")
    if plants is not None:
        from .motion import validate_plants

        validate_plants(plants, trails or [], times[0], times[-1])
    if mode == "sequence" and len(times) * len(cameras) * width * height > 8_388_608:
        raise ValueError("Use a smaller sequence or a contact sheet (8 megapixel sequence limit)")
    shapes = [_camera(cmds, name) for name in cameras]
    options = {
        "editorPanelName": panel, "widthHeight": (width, height), "percent": 100,
        "quality": 80, "viewer": False, "offScreen": True, "showOrnaments": False,
        "throwOnError": True,
    }

    with ExitStack() as stack:
        # Without this a playblast adds an empty step above the user's last edit.
        if cmds.undoInfo(query=True, state=True):
            cmds.undoInfo(stateWithoutFlush=False)
            stack.callback(cmds.undoInfo, stateWithoutFlush=True)
        if preset:
            _preset(cmds, panel, preset, stack)
        if camera is not None:
            stack.callback(cmds.modelPanel, panel, edit=True, camera=previous)
        if simple:
            if camera is not None:
                cmds.modelPanel(panel, edit=True, camera=cameras[0])
            return _image(cmds, path, original, options)

        from maya.api import OpenMaya as om

        tracks = _tracks(trails, times)
        targets = [scene.select(name).getDagPath(0) for name in focus or []]
        fps = om.MTime(1, om.MTime.kSeconds).asUnits(om.MTime.uiUnit())
        meta = {
            "mode": mode, "times": times, "fps": fps, "cameras": shapes, "scene": scene.identity(),
            "preset": preset, "trails": trails or [], "plants": plants or {}, "focus": focus or [],
            "samples": [], "aspect": width / height,
        }
        stack.callback(_restore_time, cmds, original, path.parent, options)
        for name, shape in zip(cameras, shapes):
            if camera is not None:
                cmds.modelPanel(panel, edit=True, camera=name)
            if mode == "animation":
                _movie(cmds, om, path.parent, times, options, progress)
                break
            cam = scene.select(shape).getDagPath(0)
            for frame in times:
                index = len(meta["samples"])
                _image(cmds, path.parent / f"{index}.jpg", frame, options)
                if cmds.currentTime(query=True) != frame:
                    raise RuntimeError(f"Playblast did not leave the timeline at frame {frame}")
                meta["samples"].append(_sample(om, cam, meta["aspect"], tracks, targets))
                if progress:
                    progress(index + 1, len(times) * len(cameras))
    artifacts.write(path.parent / "manifest.json", meta)
    return {"mode": mode}
