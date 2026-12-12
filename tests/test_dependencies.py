"""MItDependencyGraph reports paths from current plug back to the root."""

import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review import dependencies


def plug(name, kind, source=None):
    return SimpleNamespace(name=name, node=lambda: SimpleNamespace(typeName=kind),
                           sourceWithConversion=lambda: source)


class DependencyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.om = Mock()
        self.om.MFnDependencyNode.side_effect = lambda node: node
        stack.enter_context(patch.dict(sys.modules, {"maya.api": SimpleNamespace(OpenMaya=self.om)}))
        self.a = plug("|driver.tx", "transform")
        self.b = plug("blend.input[7]", "blendWeighted", self.a)
        self.c = plug("blend.output", "blendWeighted")
        self.d = plug("|joint.ty", "joint", self.c)
        stack.enter_context(patch.object(dependencies, "_root", return_value=(self.a, None, "driver")))
        stack.enter_context(patch.object(dependencies, "_plug_name", side_effect=lambda _, p, *a: p.name))

    def paths(self, *paths):
        iterator = self.om.MItDependencyGraph.return_value
        iterator.nodeDepth = 1  # Maya can report 1 even across multiple connections.
        iterator.isDone.side_effect = [False] * len(paths) + [True]
        iterator.getPlugPath.side_effect = paths
        return iterator

    def test_filter_preserves_path_and_depth_counts_only_wires(self):
        self.paths([self.b, self.a], [self.d, self.c, self.b, self.a])
        report = dependencies.trace("|driver.tx", depth=2, types="joint")
        self.assertEqual(report["matches"], {"|joint.ty": "joint"})
        self.assertEqual(report["wires"], [("|driver.tx", "blend.input[7]"),
                                           ("blend.output", "|joint.ty")])
        self.assertEqual(report["affects"], [("blend.input[7]", "blend.output")])
        self.assertEqual(report["truncated"], [])
        dg = self.om.MItDependencyGraph
        dg.assert_called_once_with(self.a, self.om.MFn.kInvalid, dg.kDownstream,
                                   dg.kBreadthFirst, dg.kPlugLevel)

    def test_upstream_preserves_data_direction_and_deduplicates(self):
        self.paths([self.c, self.d], [self.a, self.b, self.c, self.d])
        report = dependencies.trace("|joint", direction="upstream")
        self.assertEqual(report["wires"], [("blend.output", "|joint.ty"),
                                           ("|driver.tx", "blend.input[7]")])
        self.assertEqual(report["affects"], [("blend.input[7]", "blend.output")])

    def test_bounds_apply_to_consecutive_wires_and_dense_filtered_graphs(self):
        other = plug("other.input", "other", self.b)
        paths = [[self.b, self.a], [other, self.b, self.a]]
        iterator = self.paths(*paths)
        report = dependencies.trace("driver", depth=1)
        iterator.prune.assert_called_once()
        self.assertEqual(report["truncated"], ["depth"])
        self.assertNotIn("other.input", report["matches"])
        self.paths(*paths)
        self.assertEqual(dependencies.trace("driver", limit=1)["truncated"], ["limit"])
        with patch.object(dependencies, "_MAX_VISITS", 1):
            self.paths(*paths)
            report = dependencies.trace("driver", types=["joint"])
            self.assertEqual(report["truncated"], ["visits"])
            self.assertFalse(report["matches"])

    def test_cycle_keeps_closing_wire_without_duplicate_edges(self):
        self.a.sourceWithConversion = lambda: self.b
        self.paths([self.b, self.a], [self.a, self.b, self.a],
                   [self.b, self.a, self.b, self.a])
        report = dependencies.trace("driver.tx")
        self.assertEqual(report["wires"], [("|driver.tx", "blend.input[7]"),
                                           ("blend.input[7]", "|driver.tx")])
        self.assertFalse(report["affects"])

    def test_invalid_queries(self):
        for options in ({"depth": True}, {"depth": 0}, {"limit": 51},
                        {"direction": "both"}, {"types": [""]}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                dependencies.trace("driver", **options)
        self.om.MItDependencyGraph.assert_not_called()
