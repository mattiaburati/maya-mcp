"""Integration of status polling, scene guards and the one-shot dispatcher."""

import json
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import maya_mcp_bridge as bridge
import maya_mcp_server as server
from maya_review import artifacts, scene


def dispatch(operation, arguments, port, session, timeout):
    payload = server.encode_request(operation, arguments, None)
    return json.loads(bridge.dispatch(payload.decode("ascii")))


def run(**kwargs):
    response = server.call("execute_python", kwargs)
    value = json.loads(response.content[0].text)
    if response.isError != (not value["ok"]):
        raise AssertionError(value)
    return value


class JobTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(tempfile, "tempdir", folder))
        stack.enter_context(patch.object(server, "select_instance", return_value={"port": 1, "session": ""}))
        self.original_send = server.send_request
        self.send = stack.enter_context(patch.object(server, "send_request", side_effect=dispatch))

    def test_poll_reads_disk_before_and_after_completion_without_repeating_the_request(self):
        self.send.side_effect = TimeoutError("busy")
        result = run(job="bake", code="progress(2, 4)\nresult = args['value']", args={"value": 21})
        self.assertFalse(result["ok"])
        self.assertEqual(result["job"], "bake")
        self.assertEqual(run(job="bake")["state"], "pending")
        arguments = self.send.call_args.args[1]
        job = artifacts.Job(arguments["job_dir"])
        job.progress(1, 4)
        self.assertEqual(run(job="bake")["done"], 1)
        self.assertTrue(dispatch(*self.send.call_args.args, **self.send.call_args.kwargs)["ok"])
        finished = run(job="bake")
        self.assertEqual(finished["state"], "completed")
        self.assertEqual(finished["result"], 21)
        self.assertFalse(run(job="bake", code="result = 22")["ok"])
        self.send.assert_called_once()

    def test_failed_and_spilled_jobs_keep_the_original_result(self):
        run(job="fail", code="result = {1, 2}")
        failure = run(job="fail")
        self.assertEqual(failure["state"], "failed")
        self.assertTrue(failure["script_completed"])
        run(job="large", code="result = 'x' * 15000")
        self.assertTrue(Path(run(job="large")["output_file"]).is_file())
        self.assertEqual(self.send.call_count, 2)

    def test_job_failure_before_send_is_final(self):
        self.send.side_effect = self.original_send
        with patch.object(server.socket, "create_connection", side_effect=ConnectionRefusedError):
            failure = run(job="offline", code="result = 1")
        self.assertIn("not sent", failure["note"])
        self.assertEqual(run(job="offline")["state"], "failed")

    def test_guard_rejects_replaced_node_and_reopened_scene_before_execution(self):
        with patch.object(scene, "identity", return_value="scene1") as identity, \
                patch.object(scene, "_node_ids", return_value={"joint": "old"}) as ids, \
                patch.object(bridge, "execute_python", return_value=True) as execute:
            key = scene.guard(["joint"])
            self.assertTrue(run(code="edit()", guard=key)["ok"])
            ids.return_value = {"joint": "new"}
            self.assertIn("identity changed", run(code="edit()", guard=key)["error"])
            identity.return_value = "scene2"
            self.assertIn("Scene changed", run(code="edit()", guard=key)["error"])
            execute.assert_called_once_with(code="edit()")

    def test_expiry_only_removes_our_known_outputs(self):
        for key in ["../other", "", "a/b", "x" * 49]:
            with self.subTest(key=key):
                self.assertFalse(run(job=key, code="result=1")["ok"])
        self.send.assert_not_called()
        run(job="temp", code="result = 1")
        folder = artifacts.directory("job", "temp")
        unrelated = folder / "unrelated.json"
        unrelated.write_text("{}")
        key = artifacts.save_json("snapshot", {"a": 1})
        artifacts.cleanup(3600, time.time() + 7200)
        self.assertEqual(list(folder.iterdir()), [unrelated])
        self.assertFalse(artifacts.directory("snapshot", key).exists())
