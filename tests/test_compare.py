"""Comparison checks with synthetic scene data and real local snapshots."""
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review import compare


def skin(rows, **changes):
    return {
        "name": "skin", "uuid": "cluster-id", "mesh": "mesh-id", "topology": "a",
        "influences": {"id1": "|root", "id2": "|toe"}, "rows": rows, **changes,
    }


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.cmds = SimpleNamespace(currentTime=Mock(return_value=4), pluginInfo=Mock(return_value=True))
        maya = SimpleNamespace(cmds=self.cmds)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, {"maya": maya}))
        self.scene = stack.enter_context(patch.object(compare, "identity", return_value="scene-id"))
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(tempfile, "tempdir", folder))

    def test_detects_moved_and_replaced_transforms_and_stale_snapshots(self):
        def node(uid, x):
            return {"|joint": {"uuid": uid, "matrix": [x] + [0.0] * 15}}

        with patch.object(compare, "_transforms", return_value=node("a", 0)) as transforms:
            snapshot = compare.snapshot(nodes=["joint"])["snapshot"]
            transforms.return_value = node("a", 1)
            self.assertEqual(compare.diff(snapshot)["changed_nodes"]["examples"], ["|joint"])
            transforms.return_value = node("b", 0)
            with self.assertRaisesRegex(ValueError, "Replaced node"):
                compare.diff(snapshot)
            self.cmds.currentTime.return_value = 5
            with self.assertRaisesRegex(ValueError, "original scene and frame"):
                compare.diff(snapshot)
            self.cmds.currentTime.return_value = 4
            self.scene.return_value = "reopened"
            with self.assertRaisesRegex(ValueError, "original scene and frame"):
                compare.diff(snapshot)

    def test_changed_skin_is_bounded_and_reports_unexpected_vertices(self):
        before = skin([{"id1": 1.0}] * 20)
        after = skin([{"id1": 0.6, "id2": 0.4}] * 19 + [{"id2": 0.9}])
        with patch.object(compare, "_transforms", return_value={}), \
                patch.object(compare, "_skin", side_effect=[before, after]):
            snapshot = compare.snapshot(skin="skin")["snapshot"]
            report = compare.diff(snapshot, expected_vertices=range(18))["skin"]
        self.assertEqual(report["changed_vertices"], {"count": 20, "examples": [0, 1, 2, 3, 4]})
        self.assertEqual(report["changed_influences"]["examples"], ["|root", "|toe"])
        self.assertEqual(report["outside_expected"]["examples"], [18, 19])
        self.assertEqual(report["non_normalized"]["examples"], [19])
        self.assertEqual(report["max_delta"], 1.0)

    def test_influence_identity_and_tolerance(self):
        old = skin([{"id1": 1.0}])
        new = skin([{"id1": 1 - 1e-8, "id3": 1e-8}], influences={"id3": "|new", "id1": "|root"})
        diff = compare._skin_diff(old, new, [], 1e-6)
        self.assertEqual(diff["added"]["examples"], ["|new"])
        self.assertEqual(diff["removed"]["examples"], ["|toe"])
        self.assertEqual(diff["changed_vertices"]["count"], 0)
        self.assertEqual(compare._skin_diff(old, new, [], 0)["outside_expected"]["count"], 1)
        with self.assertRaisesRegex(ValueError, "vertex indices"):
            compare._skin_diff(old, new, [1], 0)

    def test_refuses_unrelated_or_reindexed_geometry(self):
        before = skin([{"id1": 1.0}])
        for field in ("mesh", "uuid", "topology", "rows"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "topology"):
                compare._skin_diff(before, {**before, field: []}, None, 0)

    def test_mask_counts_only_exact_zeroes_and_once_per_vertex(self):
        weights = {"mask": [0, 1e-12, 0, 1], 0: [1, 1, 0, 0], 1: [1, 1, 0, 1]}
        layer = SimpleNamespace(id=1, name="foot", get_weights=weights.get, get_used_influences=lambda: [0, 1])
        layers = SimpleNamespace(is_enabled=lambda: True, list=lambda: [layer])
        api = SimpleNamespace(Layers=lambda name: layers, NamedPaintTarget=SimpleNamespace(MASK="mask"))
        with patch.dict(sys.modules, {"ngSkinTools2.api": api}):
            report = compare._mask_residues("skin", 4)
            self.assertEqual(report["count"], 1)
            self.assertEqual(report["examples"][0]["vertices"]["examples"], [0])
            weights["mask"] = []
            self.assertEqual(compare._mask_residues("skin", 4)["count"], 0)
        self.cmds.pluginInfo.return_value = False
        with self.assertRaisesRegex(RuntimeError, "already be loaded"):
            compare._mask_residues("skin", 4)
