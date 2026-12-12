"""Playblast plans, restoration and composition of synthetic, local image results."""

import base64
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import maya_mcp_server as server
from maya_review import artifacts, viewport


def manifest(folder, color):
    data = {"mode": "contact_sheet", "times": [2, 4], "fps": 30, "cameras": ["front"],
            "scene": "one", "preset": "mesh", "trails": ["foot"], "focus": [],
            "plants": {"foot": [[2, 2]]}, "aspect": 160 / 96,
            "samples": [{"view": [1], "points": [[[0.35, 0.6], [0.5, 0.4], [0.65, 0.6]]]}
                        for _ in range(2)]}
    artifacts.write(folder / "manifest.json", data)
    for i in range(2):
        Image.new("RGB", (160, 96), color).save(folder / f"{i}.jpg")
    return data


def decode(item):
    with Image.open(BytesIO(base64.b64decode(item.data))) as image:
        return image.convert("RGB")


class ViewportTests(unittest.TestCase):
    def test_sparse_poses_still_draw_each_intervening_frame(self):
        with patch("maya_review.motion.sample_world", return_value=(24, "y", {})) as sample:
            viewport._tracks(["foot"], [1, 4, 9])
            sample.assert_called_once_with(["foot"], range(1, 10))
            with self.assertRaisesRegex(ValueError, "600 frames"):
                viewport._tracks(["foot"], [1, 601])

    def test_planner_preserves_endpoints_and_bounds_context(self):
        for views in range(1, 5):
            mode, times = viewport.plan(None, None, -20, 200, views, 5)
            self.assertEqual(mode, "contact_sheet")
            self.assertEqual([times[0], times[-1]], [-20, 200])
            self.assertLessEqual(len(times) * views, 24)
            self.assertEqual(times, sorted(set(times)))
        self.assertEqual(viewport.plan(None, None, None, None, 1, 1.5), ("frame", [1.5]))
        self.assertEqual(viewport.plan("sequence", None, 2, 4, 1, 5), ("sequence", [2, 3, 4]))
        for options in [(None, [2, 1], None, None, 1), (None, [2], 1, 2, 1),
                        (None, [], None, None, 1), (None, None, 1, None, 1),
                        ("animation", None, 1, 2, 2), ("animation", None, 1, 601, 1),
                        ("sequence", None, 1, 13, 1), ("frame", None, 1, 2, 1)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                viewport.plan(*options, current=1)

    def test_frame_failure_restores_time_preset_camera_and_undo(self):
        cmds = Mock()
        cmds.getPanel.return_value = ["panel"]
        cmds.nodeType.return_value = "camera"
        cmds.modelPanel.return_value = "persp"
        cmds.modelEditor.return_value = True
        cmds.currentTime.side_effect = [5, 2, 2, 5]
        cmds.playblast.side_effect = RuntimeError("cancelled")
        maya = SimpleNamespace(cmds=cmds)
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(sys.modules, {"maya": maya, "maya.cmds": cmds, "maya.api": Mock()}), \
                patch.object(viewport.scene, "select"), patch.object(viewport.scene, "identity"), \
                self.assertRaisesRegex(RuntimeError, "cancelled"):
            viewport.capture_viewport(Path(folder) / "x.jpg", panel="panel", camera="front",
                                      frames=[2, 3], preset="wireframe")
        self.assertEqual(cmds.currentTime.call_args.args, (5,))
        self.assertTrue(cmds.modelEditor.call_args.kwargs["grid"])
        self.assertEqual(cmds.modelPanel.call_args.kwargs["camera"], "persp")
        self.assertEqual(cmds.undoInfo.call_args.kwargs, {"stateWithoutFlush": True})

    def test_native_webm_codec_progress_and_callback_lifetime(self):
        cmds, om, progress = Mock(), Mock(), Mock()
        frame = Mock()
        frame.asUnits.return_value = 5

        def blast(**options):
            self.assertEqual((options["format"], options["compression"]), ("webm", "vp8"))
            om.MDGMessage.addTimeChangeCallback.call_args.args[0](frame, None)
            Path(options["filename"]).write_bytes(bytes.fromhex("1a45dfa3"))

        cmds.playblast.side_effect = blast
        with tempfile.TemporaryDirectory() as root:
            viewport._movie(cmds, om, Path(root), [3, 8], {}, progress)
            progress.assert_called_once_with(2, 6)
            om.MMessage.removeCallback.assert_called_once()
            cmds.playblast.side_effect = RuntimeError("cancelled")
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                viewport._movie(cmds, om, Path(root), [3, 8], {}, progress)
            self.assertEqual(om.MMessage.removeCallback.call_count, 2)

    def test_sheet_sequence_and_comparison_reuse_local_images(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root), \
                patch.object(server, "request") as send:
            a = artifacts.create("job", "before")
            b = artifacts.create("job", "after")
            manifest(a, "red")
            data = manifest(b, "blue")
            artifacts.write(b / "request.json", {"operation": "capture_viewport", "compare": "before"})
            response = {"ok": True, "result": {"mode": "contact_sheet"}}
            artifacts.write(b / "status.json", {"state": "completed", "response": response})
            sheet = server.call("execute_python", {"job": "after"})
            send.assert_not_called()
            self.assertEqual(len(sheet.content), 1)
            pixels = decode(sheet.content[0])
            self.assertGreater(pixels.getpixel((40, 80))[0], 240)
            self.assertGreater(pixels.getpixel((200, 80))[2], 240)
            overlay = server._capture_result(b, response, "before", True)
            self.assertAlmostEqual(decode(overlay.content[0]).getpixel((40, 80))[0], 127, delta=4)
            artifacts.write(b / "manifest.json", {**data, "mode": "sequence"})
            self.assertEqual(len(server._capture_result(b, response).content), 2)
            data["samples"][0]["view"] = [2]
            artifacts.write(b / "manifest.json", data)
            with self.assertRaisesRegex(ValueError, "projection"):
                server._capture_result(b, response, "before")
