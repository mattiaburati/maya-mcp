"""Motion measurements on synthetic world samples, independent of Maya."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review import motion


def line(*xs):
    return [((x, 0, 0), (0, 0, 0, 1)) for x in xs]


class MotionTests(unittest.TestCase):
    def setUp(self):
        sample = patch.object(motion, "sample_world")
        turn = patch.object(motion, "_turn", return_value=(0, 0, 0))
        self.sample = sample.start()
        self.turn = turn.start()
        self.addCleanup(sample.stop)
        self.addCleanup(turn.stop)

    def test_loop_reports_velocity_reversal_despite_identical_endpoints(self):
        self.sample.return_value = (10, "y", {"hand": line(1, 3, 1)})
        self.turn.side_effect = [(0, 5, 0), (0, -5, 0), (0, 0, 0)]
        result = motion.analyze(["hand"], 10, 12, loop=True)
        hand = result["nodes"]["hand"]
        self.assertEqual(hand["arc_cm"], 4)
        self.assertEqual(hand["peak_cm_s"], [11, 20])
        self.assertEqual(hand["peak_cm_s2"], [11, 400])
        self.assertEqual(hand["peak_deg_s"], [11, 50])
        self.assertEqual(hand["loop"], {"cm": 0, "deg": 0, "cm_s": 40, "deg_s": 100})
        self.assertNotIn("samples", hand)

    def test_contact_uses_window_origin_and_compensates_only_horizontal_travel(self):
        points = [(50, 0, 0), (0, 2, 1), (-1, 2, 0.5), (-2, 2.5, 2)]
        self.sample.return_value = (30, "z", {"foot": [(p, (0, 0, 0, 1)) for p in points]})
        result = motion.analyze(["foot"], -1, 2, plants={"foot": [[0, 2]]},
                                ground_cm=1, travel_cm=[3, 0, 0], samples=True)
        foot = result["nodes"]["foot"]
        self.assertEqual(foot["plants"], [{"range": [0, 2], "drift_cm": [2, 0.5],
                                          "min_gap_cm": [1, -0.5], "max_gap_cm": [2, 1]}])
        self.assertEqual(foot["samples"][-1], [-2, 2.5, 2, 0, 0, 0, 1])

    def test_stretch_measures_segments_and_peak_lag_requires_unique_peaks(self):
        tracks = {"body": line(0, 0, 0), "elbow": line(2, 4, 3), "hand": line(1, 1, -1)}
        self.sample.return_value = (24, "y", tracks)
        names = list(tracks)
        result = motion.analyze(names, 0, 2, chains=[names],
                                follow=[["elbow", "hand"], ["body", "hand"]])
        chain = result["chains"][0]
        self.assertEqual(chain["base_cm"], 3)
        self.assertEqual(chain["max_pct"], [1, 133.333333])
        self.assertEqual(result["follow"][0]["peak_lag_frames"], 1)
        self.assertIsNone(result["follow"][1]["peak_lag_frames"])
        tracks["elbow"] = line(0, 1, 2)
        with self.assertRaisesRegex(ValueError, "zero length"):
            motion.analyze(names, 0, 2, chains=[["body", "elbow"]])

    def test_invalid_queries_fail_before_evaluating_maya(self):
        for options in ({"plants": {"a": [[-1, 2]]}}, {"ground_cm": 0},
                        {"chains": [["a", "missing"]]}, {"follow": [["a"]]}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                motion.analyze(["a"], 0, 2, **options)
        for end in (1, 50000):
            with self.assertRaises(ValueError):
                motion.analyze(["a"], 0, end)
        self.sample.assert_not_called()
