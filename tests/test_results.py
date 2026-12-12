"""Selective local reads do not enter Maya or repeat the original job."""

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import maya_mcp_bridge as bridge
import maya_mcp_server as server
from maya_review import artifacts, results


class ResultTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(tempfile, "tempdir", directory))
        request = stack.enter_context(patch.object(server, "request"))
        self.addCleanup(request.assert_not_called)

    def query(self, key, **options):
        reply = server.call("execute_python", {"read": key, "args": options})
        self.assertFalse(reply.isError, reply.content[0].text)
        response = json.loads(reply.content[0].text)
        self.assertTrue(response["snapshot"])
        return response["result"]

    def test_spill_and_job_use_identical_paths(self):
        data = {"channels": {f"|rig|arm{i}.rx": {"lock": True, "value": i} for i in range(500)}}
        response = json.loads(bridge._encode({"ok": True, "result": data}))
        output = json.loads(server.text_result(response).content[0].text)
        self.assertIn("output_file", output)
        folder = artifacts.create("job", "inspect")
        artifacts.write(folder / "request.json", {"operation": "execute_python"})
        artifacts.Job(folder).update("completed", response=response)
        for key in (output["result_id"], "job:inspect"):
            page = self.query(key, path=["channels"], match="ARM4", fields=["value"], limit=1)
            self.assertEqual(page["rows"], [{"key": "|rig|arm4.rx", "value": {"value": 4}}])
            self.assertEqual(page["next"], 1)
            self.assertEqual(self.query(key, path=["channels", "|rig|arm4.rx", "value"]), {"value": 4})

    def test_saved_rig_and_list_pagination(self):
        rig = {"groups": {"joints": {"|root": {"custom": ["torso", "arm", "Arm_R"]}}}}
        key = "rig:" + artifacts.save_json("rig", rig)
        path = ["groups", "joints", "|root", "custom"]
        page = self.query(key, path=path, match="arm", offset=1)
        self.assertEqual(page, {"count": 3, "rows": [{"key": 2, "value": "Arm_R"}]})
        self.assertEqual(self.query(key, path=[*path, 0]), {"value": "torso"})
        self.assertFalse(self.query(key, path=path, match="value")["rows"])

    def test_diff_distinguishes_null_removals_and_field_changes(self):
        old = results.save({"a": 1, "b": None, "c": 2})["result_id"]
        key = results.save({"a": 3, "c": 2, "d": None})["result_id"]
        self.assertEqual(self.query(key, compare=old)["rows"], [
            {"key": "a", "before": 1, "after": 3}, {"key": "d", "after": None},
            {"key": "b", "before": None},
        ])
        first = results.save([{"v": 3, "frame": 1}])["result_id"]
        second = results.save([{"v": 3, "frame": 2}])["result_id"]
        self.assertEqual(self.query(second, compare=first, fields=["v"])["rows"], [])
        flag = results.save([{"enabled": True}])["result_id"]
        number = results.save([{"enabled": 1}])["result_id"]
        self.assertEqual(len(self.query(number, compare=flag)["rows"]), 1)

    def test_budget_and_large_scalar_drilldown(self):
        key = results.save(["a" * 3000, "b" * 3000, "c" * 8000])["result_id"]
        self.assertEqual(self.query(key)["next"], 1)
        self.assertEqual(self.query(key, offset=2)["rows"], [{"key": 2, "omitted": {"value": 8000}}])
        first = self.query(key, path=[2])
        second = self.query(key, path=[2], offset=first["next"])
        self.assertEqual(first["value"] + second["value"], "c" * 8000)

    def test_invalid_queries_cannot_fall_through_to_execution(self):
        key = results.save(["a"])["result_id"]
        for query in [{"read": "../escape"}, {"read": "rig:../../x"}, {"read": "job:missing"},
                      {"read": key, "code": "raise AssertionError"}, {"read": key, "job": "x"},
                      {"read": key, "args": {"limit": 999}}, {"read": key, "args": {"path": [-1]}},
                      {"read": key, "args": {"path": ["0"]}}, {"read": key, "args": {"offset": -1}}]:
            with self.subTest(query=query):
                response = server.call("execute_python", query)
                self.assertTrue(response.isError)
                self.assertNotIn("Execution may have occurred", response.content[0].text)
