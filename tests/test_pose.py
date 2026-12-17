"""Read-only pose inspection and kinematic audit checks without a live Maya."""

import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review import pose

IDENTITY_MAT = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def trs(tx=0.0, ty=0.0, tz=0.0, rx=0.0, ry=0.0, rz=0.0, sx=1.0, sy=1.0, sz=1.0):
    return {
        "translateX": tx, "translateY": ty, "translateZ": tz,
        "rotateX": rx, "rotateY": ry, "rotateZ": rz,
        "scaleX": sx, "scaleY": sy, "scaleZ": sz,
    }


def make_meta(path, *, order="xyz", keyable=None, locked=None, limits=None,
              bone=None, manual_non_keyable=None, kind="transform"):
    return {
        "path": path,
        "type": kind,
        "axes": {"order": order, "world_xyz": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]},
        "keyable": list(keyable or ["rotateX", "rotateY", "rotateZ"]),
        "locked": list(locked or []),
        "limits": dict(limits or {}),
        "attr_limits": {},
        "bone": bone,
        "manual_non_keyable": list(manual_non_keyable or []),
    }


class PoseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.cmds = Mock()
        self.cmds.currentTime.return_value = 12
        self.cmds.currentUnit.return_value = "deg"
        modules = {"maya": SimpleNamespace(cmds=self.cmds), "maya.cmds": self.cmds}
        stack.enter_context(patch.dict(sys.modules, modules))

    def test_gimbal_angle_respects_rotate_order_and_periodicity(self):
        self.assertEqual(pose._gimbal_angle((10, 82, 0), "xyz"), ("rotateY", 82.0))
        self.assertEqual(pose._gimbal_angle((85, 0, 0), "zxy"), ("rotateX", 85.0))
        self.assertEqual(pose._gimbal_angle((0, 100, 0), "xyz"), ("rotateY", 80.0))
        self.assertEqual(pose._gimbal_angle((0, -270, 0), "xyz"), ("rotateY", 90.0))
        self.assertEqual(pose._gimbal_angle((0, 180, 0), "xyz"), ("rotateY", 0.0))

    def test_bone_axis_identifies_twist_and_swing_axes_or_none_when_ambiguous(self):
        axes = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        bone = pose._bone_axis((0, 0, 0), (10, 0.5, 0), axes)
        self.assertEqual(bone["twist_axis"], "rotateX")
        self.assertEqual(bone["direction"], "+x")
        self.assertEqual(bone["swing_axes"], ["rotateY", "rotateZ"])
        self.assertIsNone(pose._bone_axis((0, 0, 0), (1, 1, 1), axes))

    def test_inspect_reports_axes_limits_bone_and_warnings_without_mutating(self):
        cmds = self.cmds
        cmds.currentUnit.return_value = "rad"
        dag = Mock()
        dag.fullPathName.return_value = "|rig|Forearm_JNT"

        def xform_side_effect(path, **kw):
            if path == "|rig|Wrist_JNT":
                return (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 20, 0, 0, 1)
            return IDENTITY_MAT

        cmds.xform.side_effect = xform_side_effect
        cmds.nodeType.side_effect = lambda p: "joint"
        cmds.getAttr.side_effect = lambda plug, **kw: (
            "xyz" if kw.get("asString") else [(0.0, 15.0, 0.0)] if plug.endswith(".preferredAngle") else [(0.0, 0.0, 0.0)]
        )
        cmds.listAttr.side_effect = lambda path, **kw: (
            ["rotateX", "rotateY"] if kw.get("keyable") else []
        )
        cmds.transformLimits.side_effect = lambda path, **kw: (
            [True, True] if kw.get("erx") else [-1.0, 1.0] if kw.get("rx") else [False, False]
        )
        cmds.listRelatives.return_value = ["|rig|Wrist_JNT"]
        cmds.listConnections.return_value = []

        with patch.object(pose, "transform", return_value=dag), \
                patch.object(pose, "sample_local", return_value={"Forearm": [trs(rx=85.0, ry=80.0, rz=12.0)]}):
            report = pose.inspect(["Forearm"])

        ctrl = report["controls"]["Forearm"]
        self.assertEqual(report["frame"], 12)
        self.assertEqual(ctrl["rotate_order"], "xyz")
        self.assertEqual(ctrl["gimbal_axis"], "rotateY")
        self.assertEqual(ctrl["bone_axis"]["twist_axis"], "rotateX")
        self.assertEqual(ctrl["preferred_angle"], [0.0, 15.0, 0.0])
        self.assertAlmostEqual(ctrl["limits"]["rotateX"][1], 57.29578, places=4)
        warnings = ctrl["warnings"]
        self.assertIn("limit_violations", warnings)
        self.assertIn("gimbal_risk", warnings)
        self.assertIn("high_twist", warnings)
        self.assertEqual(warnings["non_keyable_edits"], {"rotateZ": [12, 12.0]})
        cmds.setAttr.assert_not_called()
        cmds.select.assert_not_called()

    def test_audit_catches_limits_gimbal_flips_twist_and_non_keyable_edits(self):
        neck_meta = make_meta(
            "|rig|Neck", order="zxy",
            keyable=["rotateX", "rotateY", "rotateZ"],
            limits={"rotateY": [-65.0, 65.0]},
            bone={"twist_axis": "rotateY", "direction": "+y", "alignment": 1.0,
                  "swing_axes": ["rotateX", "rotateZ"]},
        )
        elbow_meta = make_meta(
            "|rig|Elbow", order="xyz",
            keyable=["rotateY"],
            manual_non_keyable=["translateX", "rotateX", "rotateZ"],
            kind="joint",
        )
        metas = {"Neck": neck_meta, "Elbow": elbow_meta}
        local = {
            "Neck": [
                trs(rx=10.0, ry=-170.0, rz=0.0),
                trs(rx=82.0, ry=175.0, rz=0.0),
                trs(rx=15.0, ry=90.0, rz=0.0),
            ],
            "Elbow": [
                trs(tx=25.0, rx=0.0, ry=45.0, rz=0.0),
                trs(tx=25.0, rx=20.0, ry=155.0, rz=0.0),
                trs(tx=28.0, rx=0.0, ry=60.0, rz=0.0),
            ],
        }
        with patch.object(pose, "_node_meta", side_effect=lambda c, n, u: metas[n]), \
                patch.object(pose, "sample_local", return_value=local):
            report = pose.audit(
                ["Neck", "Elbow"], 1, 3,
                limits={"Elbow": {"rotateY": [0.0, 145.0]}},
            )

        self.assertFalse(report["ok_pose"])
        self.assertEqual(report["range"], [1, 3])
        self.assertEqual(report["clean_nodes"], 0)
        neck = report["flagged_nodes"]["Neck"]
        self.assertEqual(neck["limit_violations"]["rotateY"]["frames"], 3)
        self.assertEqual(neck["limit_violations"]["rotateY"]["worst"], [2, 175.0])
        self.assertEqual(neck["gimbal_risk"]["axis"], "rotateX")
        self.assertEqual(neck["gimbal_risk"]["worst"], [2, 82.0])
        self.assertEqual(neck["euler_flips"], [[2, "rotateY", 345.0]])
        self.assertEqual(neck["high_twist"]["worst"], [2, 175.0])
        self.assertEqual(neck["high_rotation"]["worst"], [2, 175.0])

        elbow = report["flagged_nodes"]["Elbow"]
        self.assertEqual(elbow["limit_violations"]["rotateY"]["worst"], [2, 155.0])
        self.assertEqual(elbow["non_keyable_edits"], {"rotateX": [2, 20.0], "translateX": [3, 28.0]})

    def test_audit_ignores_constant_joint_bone_offset_on_non_keyable_translate(self):
        elbow_meta = make_meta(
            "|rig|Elbow", order="xyz", keyable=["rotateY"],
            manual_non_keyable=["translateX", "translateY", "translateZ", "rotateX", "rotateZ"],
            kind="joint",
        )
        local = {"Elbow": [trs(tx=28.5, ry=30.0), trs(tx=28.5, ry=60.0)]}
        with patch.object(pose, "_node_meta", return_value=elbow_meta), \
                patch.object(pose, "sample_local", return_value=local):
            report = pose.audit(["Elbow"], 0, 1)
        self.assertTrue(report["ok_pose"])
        self.assertEqual(report["clean_nodes"], 1)
        self.assertEqual(report["flagged_nodes"], {})

    def test_audit_chains_detects_straight_lock_stretch_and_pole_flip_across_straight_frame(self):
        # Frame 0: bent +Z; Frame 1: straight-locked; Frame 2: bent -Z (flipped!) + stretched.
        q = (0, 0, 0, 1)
        world = (24, "y", {
            "Sh": [((0, 0, 0), q), ((0, 0, 0), q), ((0, 0, 0), q)],
            "El": [((10, 0, 2), q), ((10, 0, 0), q), ((10, 0, -3), q)],
            "Wr": [((20, 0, 0), q), ((20, 0, 0), q), ((24, 0, 0), q)],
        })
        clean_meta = make_meta("|rig|Sh")
        with patch.object(pose, "_node_meta", return_value=clean_meta), \
                patch.object(pose, "sample_local", return_value={"Sh": [trs(), trs(), trs()]}), \
                patch.object(pose.motion, "sample_world", return_value=world):
            report = pose.audit(["Sh"], 0, 2, chains=[["Sh", "El", "Wr"]])

        self.assertFalse(report["ok_pose"])
        chain = report["flagged_chains"][0]
        self.assertEqual(chain["nodes"], ["Sh", "El", "Wr"])
        issues = chain["issues"]
        self.assertEqual(issues["straight_lock"]["min_bend_deg"], [1, 0.0])
        self.assertEqual(issues["pole_flips"], [[2, 180.0]])
        self.assertGreater(issues["stretch_pct"][1], 1.0)

    def test_invalid_inputs_fail_before_querying_maya(self):
        for bad_nodes in ([], ["a", "a"], [""], "a"):
            with self.assertRaises(ValueError):
                pose.inspect(bad_nodes)
        for kwargs in (
            {"start": None, "end": 5},
            {"start": 5, "end": 2},
            {"gimbal_deg": 90.0},
            {"limits": {"other": {"rotateX": [0, 10]}}},
            {"limits": {"a": {"bad": [0, 10]}}},
            {"limits": {"a": {"rotateX": [20, 10]}}},
            {"chains": [["a", "b"]]},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                pose.audit(["a"], **kwargs)
        self.cmds.currentTime.assert_not_called()
