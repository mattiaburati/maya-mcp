import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from maya_review.meshquery import MeshQuery
from maya_review.uv_flow import audit


def grid():
    points = [[x, y, 0] for y in range(3) for x in range(3)]
    vertices = [v for i in [0, 1, 3, 4] for v in [i, i+1, i+4, i+3]]
    triangles = [i+j for i in range(0, 16, 4) for j in [0, 1, 2, 0, 2, 3]]
    return dict(p=points, faces=[[4]*4, vertices], tri=[[2]*4, triangles],
                uv=[[x/3, y/3] for x, y, _ in points], ids=[[4]*4, vertices])


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.mesh = grid()
        self.query = MeshQuery(self.mesh)

    def test_loops(self):
        self.assertEqual(self.query.loop(4, 5), [3, 4, 5])
        self.assertEqual(self.query.loops()["total"], 2)
        self.assertEqual(self.query.loops(min_angle=30)["total"], 0)
        self.assertEqual(self.query.route(3, 5), [3, 4, 5])
        with self.assertRaisesRegex(ValueError, "No interior"):
            self.query.route(3, 5, avoid=[[3, 4]])

    def test_versions(self):
        a = self.query.plan(loops=[[4, 5]])
        b = self.query.plan(regions=[[0, 1]])
        c = self.query.plan(routes=[dict(start=3, end=5)])
        self.assertEqual(a, b)
        self.assertEqual(b, c)
        self.assertEqual(len(a["charts"]), 2)
        self.assertEqual(a["non_disk"], [])
        self.assertEqual(self.query.plan(paths=a["paths"], remove=a["paths"]), self.query.plan())
        self.assertEqual(self.query.plan(paths=[[1, 4, 5]])["turns"], [4])
        self.assertEqual(self.mesh, grid())

    def test_closed(self):
        tetra = dict(p=[[0,0,0],[1,0,0],[0,1,0],[0,0,1]],
                     faces=[[3]*4, [0,2,1, 0,1,3, 1,2,3, 2,0,3]])
        q = MeshQuery(tetra)
        self.assertEqual(q.plan()["non_disk"], [0])
        self.assertEqual(q.plan(regions=[[0]])["non_disk"], [])
        with self.assertRaisesRegex(ValueError, "Ineffective"):
            q.plan(paths=[[0, 1]])

    def test_invalid(self):
        with self.assertRaises(ValueError):
            self.query.plan(regions=[[9]])
        with self.assertRaises(ValueError):
            self.query.plan(paths=[[2, 6]])
        with self.assertRaises(ValueError):
            self.query.plan(remove=[[1, 4]])

    def test_feedback(self):
        result = audit(self.mesh)
        self.assertAlmostEqual(result["max_area_ratio"], 1)
        self.assertAlmostEqual(result["mean_stretch"], 1)
        self.assertEqual(result["overlap_count"], 0)
        self.mesh["uv"][8] = [.25, .25]
        report = audit(self.mesh)
        self.assertEqual(report["worst_area_face"], 3)
        self.assertEqual(report["charts"][0]["worst"]["face"], 3)
        self.assertTrue(report["flipped"])
        self.assertTrue(report["overlap_count"])
        self.mesh["uv"] = [[0, 0]]*9
        report = audit(self.mesh)
        self.assertEqual(len(report["collapsed"]), 8)
        json.dumps(report, allow_nan=False)
