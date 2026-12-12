"""Read-only rig discovery and compact, scene-bound reports without a live Maya."""

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review import rig, scene


class RigTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(scene, "_rigs", {}))
        stack.enter_context(patch.object(scene, "_structure_callbacks", [1]))
        self.cmds = Mock()
        modules = {"maya": SimpleNamespace(cmds=self.cmds), "maya.cmds": self.cmds}
        stack.enter_context(patch.dict(sys.modules, modules))
        self.scene = stack.enter_context(patch.object(rig, "identity", return_value="scene1"))
        root = stack.enter_context(patch.object(rig, "transform"))
        root.return_value.fullPathName.return_value = "|rig"
        self.cmds.currentTime.return_value = 10

    def test_explicit_roots_and_bounds(self):
        for invalid in ([], "rig", None):
            with self.assertRaises(ValueError):
                rig.inspect(invalid)
        for invalid in (0, 21, True):
            with self.assertRaises(ValueError):
                rig.inspect(["rig"], limit=invalid)
        self.cmds.ls.assert_not_called()

    def test_bilateral_names_preserve_namespaces_and_branch(self):
        self.assertEqual(rig._peer("|L:body|L:Left_leg|L:knee_L"), "|L:body|L:Right_leg|L:knee_R")
        self.assertEqual(rig._peer("|L:clavicle|elbow"), "|L:clavicle|elbow")

    def test_structure_is_reused_but_channel_details_remain_live(self):
        cmds = self.cmds
        cmds.ls.side_effect = lambda *a, **k: ["|rig|ctrl"] if k.get("type") == "transform" else []
        cmds.nodeType.return_value = "transform"
        cmds.listConnections.return_value = []
        cmds.listAttr.return_value = []
        first = rig.inspect(["rig"], match="ctrl")
        self.assertNotIn("locked", first["control_candidates"]["|rig|ctrl"])
        cmds.listAttr.side_effect = lambda *a, **k: ["rotateX"] if k.get("locked") else []
        second = rig.inspect(["rig"], match="ctrl")
        self.assertEqual(second["control_candidates"]["|rig|ctrl"]["locked"], ["rotateX"])
        cmds.nodeType.assert_called_once()
        scene._invalidate()
        rig.inspect(["rig"])
        self.assertEqual(cmds.nodeType.call_count, 2)

    def test_scene_memory_is_bounded_and_invalidated_on_new(self):
        with patch.object(scene, "_generation", "old"):
            for i in range(5):
                scene.rig_structure([str(i)], lambda: "structure")
            self.assertEqual(len(scene._rigs), 4)
            self.assertNotIn(("0",), scene._rigs)
            scene._changed()
            self.assertFalse(scene._rigs)
            self.assertNotEqual(scene._generation, "old")

    def test_watchers_are_lazy_and_removed_on_stop(self):
        om = Mock()
        with patch.dict(sys.modules, {"maya.api": SimpleNamespace(OpenMaya=om)}), \
                patch.object(scene, "_generation", None), patch.object(scene, "_callbacks", []), \
                patch.object(scene, "_structure_callbacks", []):
            generation = scene.identity()
            om.MDGMessage.addConnectionCallback.assert_not_called()
            for _ in range(2):
                scene.rig_structure(["rig"], lambda: 1)
            om.MDGMessage.addConnectionCallback.assert_called_once()
            callback = om.MSceneMessage.addNamespaceRenamedCallback.call_args.args[0]
            callback("old", "new", None)
            self.assertFalse(scene._rigs)
            self.assertEqual(scene.identity(), generation)
            registered = scene._callbacks + scene._structure_callbacks
            scene.stop()
            om.MMessage.removeCallbacks.assert_called_once_with(registered)
            self.assertFalse(scene._structure_callbacks)
            self.assertFalse(scene._callbacks)

    def test_query_and_saved_details_are_bounded_and_scene_specific(self):
        left, right = "|rig|L_Ctrl", "|rig|R_Ctrl"
        cmds = self.cmds

        def inventory(*args, **kwargs):
            if kwargs.get("type") == "transform":
                return [left, right]
            return []

        def connections(path, **kwargs):
            if path == left and kwargs.get("connections"):
                return [left + ".rotateY", "driver.out"]
            return []

        cmds.ls.side_effect = inventory
        cmds.listConnections.side_effect = connections
        cmds.nodeType.return_value = "transform"
        cmds.listAttr.side_effect = lambda path, **kw: (
            ["translateX"] if kw.get("locked") else ["IK_FK"] + [f"a{i}" for i in range(10)]
        )
        cmds.getAttr.side_effect = lambda plug, **kw: (
            "xyz" if kw.get("asString") else "enum" if kw.get("type") else 1
        )
        cmds.attributeQuery.return_value = ["FK:IK"]
        cmds.xform.return_value = [-2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 1, 2, 3, 1]
        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile, "tempdir", folder):
            summary = rig.inspect(["rig"], limit=1, save=True)
            self.assertEqual(summary["control_candidates"], [left])
            self.assertEqual(summary["counts"]["control_candidates"], 2)
            self.assertEqual(summary["counts"]["control_pairs"], 1)
            details = rig.read(summary["report_id"], match="ctrl", limit=1)
            self.assertEqual(details["control_candidates_omitted"], 1)
            self.assertEqual(details["switch_candidates"][left + ".IK_FK"]["enum"], ["FK:IK"])
            control = details["control_candidates"][left]
            self.assertEqual(control["name_peer"], right)
            self.assertEqual(control["axes"]["world_xyz"], [[-1, 0, 0], None, [0, 0, 1]])
            self.assertEqual(control["locked"], ["translateX"])
            self.assertEqual(control["incoming"], {"rotateY": "driver.out"})
            self.assertEqual(control["custom_omitted"], 3)
            self.assertIn("stale", details["snapshot"])
            self.scene.return_value = "scene2"
            with self.assertRaisesRegex(ValueError, "another scene"):
                rig.read(summary["report_id"])
        cmds.currentTime.assert_called_once_with(query=True)
        cmds.setAttr.assert_not_called()
        cmds.select.assert_not_called()

    def test_layers_and_skin_discovery_respect_subtree(self):
        cmds = self.cmds
        cmds.ls.side_effect = [["walk"], ["|rig|leg.rx", "|other|leg.rx"], ["|rig|mesh"],
                               ["skin"], ["|rig|mesh"]]
        cmds.animLayer.return_value = ["rig|leg.rx", "other|leg.rx"]
        cmds.getAttr.return_value = False
        layers = rig._layers(cmds, {"|rig|leg"})
        self.assertEqual(layers["walk"]["plugs"], ["|rig|leg.rx"])
        cmds.listHistory.return_value = ["skin", "blend"]
        cmds.skinCluster.side_effect = [["mesh"], ["hip", "leg"]]
        skins = rig._skins(cmds, ["|rig"], {})
        self.assertEqual(skins, {"skin": {"geometry": ["|rig|mesh"], "influence_count": 2,
                                          "influences": ["hip", "leg"]}})
        cmds.listConnections.assert_not_called()
