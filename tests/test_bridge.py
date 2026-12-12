"""Focused checks for scripting isolation, output bounds, authentication and one-shot transport."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import maya_mcp_bridge as bridge
import maya_mcp_instances as instances
import maya_mcp_server as server


def execute(**arguments):
    return json.loads(bridge.dispatch(json.dumps({
        "version": bridge.PROTOCOL_VERSION,
        "operation": "execute_python", "arguments": arguments,
    })))


def run_line(line):
    return json.loads(bridge.dispatch(line.decode("ascii").rstrip("\n")))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.instance = {"pid": 123, "port": 50123, "session": "test-session"}
        self.discovery = patch.object(server.instances, "discover", return_value=[self.instance])
        self.discovery.start()
        self.addCleanup(self.discovery.stop)
        self.selection = patch.object(server, "_selected_instance", None)
        self.selection.start()
        self.addCleanup(self.selection.stop)

    def test_multiple_instances_require_selection_and_keep_target(self):
        other = {"pid": 456, "port": 50456, "session": "other-session"}
        with patch.object(server.instances, "discover", return_value=[self.instance, other]), \
                patch.object(server.socket, "create_connection") as connect:
            with patch.object(server, "send_request", side_effect=[
                {"ok": True, "result": "C:/scenes/fungus_rig.mb"},
                {"ok": True, "result": "C:/scenes/Skaarj_Rig.ma"},
            ]) as read_scene:
                result = server.call("execute_python", {"code": "result=3"})
                response = json.loads(result.content[0].text)
                self.assertTrue(result.isError)
                self.assertIn("fungus_rig.mb", response["error"])
                self.assertIn("Skaarj_Rig.ma", response["error"])
                self.assertNotIn("123", response["error"])
                self.assertEqual(response["maya_instances"], [
                    {"maya_pid": 123, "scene_name": "fungus_rig.mb", "scene": "C:/scenes/fungus_rig.mb"},
                    {"maya_pid": 456, "scene_name": "Skaarj_Rig.ma", "scene": "C:/scenes/Skaarj_Rig.ma"},
                ])
                self.assertIsNone(server._selected_instance)
                self.assertEqual(read_scene.call_count, 2)
                for call, entry in zip(read_scene.call_args_list, [self.instance, other]):
                    self.assertEqual(call.args, (
                        "execute_python", {"code": server.SCENE_QUERY}, entry["port"], entry["session"],
                    ))
                    self.assertEqual(call.kwargs, {"timeout": server.PROBE_TIMEOUT})
            connect.assert_not_called()
            client = connect.return_value.__enter__.return_value
            client.recv.return_value = b'{"ok":true,"result":3}\n'
            server.request("execute_python", {"code": "result=3", "maya_pid": 456, "timeout": 120})
            connect.assert_called_once_with((server.HOST, 50456), timeout=120)
            sent = json.loads(client.sendall.call_args.args[0])
            self.assertEqual(sent["session"], "other-session")
            self.assertEqual(sent["arguments"], {"code": "result=3"})
            self.assertEqual(server.select_instance(None), other)
        with patch.object(server, "send_request", return_value={"ok": True, "result": ""}), \
                self.assertRaisesRegex(ValueError, "session ended.*Untitled"):
            server.select_instance(None)
        self.assertEqual(server.select_instance(123), self.instance)

    def test_unreachable_instance_is_listed_without_blocking_the_choice(self):
        other = {"pid": 456, "port": 50456, "session": "other-session"}
        with patch.object(server.instances, "discover", return_value=[self.instance, other]), \
                patch.object(server, "send_request", side_effect=[
                    TimeoutError("busy"), {"ok": True, "result": "C:/scenes/a.ma"},
                ]):
            response = json.loads(server.call("execute_python", {"code": "result=3"}).content[0].text)
        self.assertEqual(response["maya_instances"][0]["scene_name"], None)
        self.assertIn("busy", response["maya_instances"][0]["unavailable"])
        self.assertEqual(response["maya_instances"][1]["scene_name"], "a.ma")
        self.assertIsNone(server._selected_instance)

    def test_no_instances_reports_registry_issues(self):
        def discover(protocol=None, issues=None):
            issues.append("Maya PID 9 runs an older bridge")
            return []
        with patch.object(server.instances, "discover", side_effect=discover), \
                patch.object(server, "send_request") as read_scene:
            response = json.loads(server.call("capture_viewport", {}).content[0].text)
            self.assertIn("No registered Maya instances", response["error"])
            self.assertEqual(response["maya_instances"], [])
            self.assertEqual(response["registry_issues"], ["Maya PID 9 runs an older bridge"])
            read_scene.assert_not_called()

    def test_invalid_timeout_is_rejected_before_sending(self):
        with patch.object(server.socket, "create_connection") as connect:
            result = server.call("execute_python", {"code": "result=1", "timeout": -1})
        self.assertTrue(result.isError)
        connect.assert_not_called()

    def test_session_mismatch_rejects_script_before_execution(self):
        with patch.object(bridge, "_instance", self.instance), \
                patch.object(bridge, "execute_python") as operation:
            result = execute(code="result=1")
            self.assertFalse(result["ok"])
            self.assertIn("session mismatch", result["error"])
            operation.assert_not_called()
            operation.return_value = 1
            line = server.encode_request("execute_python", {"code": "result=1"}, "test-session")
            self.assertTrue(run_line(line)["ok"])
            operation.assert_called_once_with(code="result=1")

    def test_authentication_rejects_foreign_input(self):
        with patch.object(bridge, "_instance", self.instance):
            for line in (b"POST / HTTP/1.1", b'python("import os")', b"\xff\xfe",
                         b'{"version":3,"session":"wrong","operation":"execute_python"}',
                         b'{"version":3,"operation":"execute_python"}'):
                with self.subTest(line=line):
                    self.assertIn("Unauthenticated", json.loads(bridge._authenticate(line))["error"])
            old = json.dumps({"version": 2, "session": "test-session"}).encode()
            self.assertIn("protocol mismatch", json.loads(bridge._authenticate(old))["error"])
            good = server.encode_request("execute_python", {"code": "x"}, "test-session")
            self.assertIsNone(bridge._authenticate(good.rstrip(b"\n")))
        with patch.object(bridge, "_instance", None):
            self.assertIsNotNone(bridge._authenticate(good.rstrip(b"\n")))

    def test_start_serves_authenticated_socket_and_stops(self):
        cmds = SimpleNamespace(about=Mock(return_value=False))
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(sys.modules, {"maya": SimpleNamespace(cmds=cmds), "maya.cmds": cmds}), \
                patch.object(bridge, "_instance", None), patch.object(bridge, "_server", None), \
                patch.object(instances, "registry_directory", return_value=Path(folder) / "reg"), \
                patch.object(bridge, "_run_on_main", side_effect=lambda f, *a: f(*a)), \
                patch.object(bridge, "_require_main_thread"), \
                patch.object(bridge.atexit, "register"):
            name = bridge.start(security_warning=False)
            port = int(name.split(":")[1])
            registration = json.loads((Path(folder) / "reg" / f"{os.getpid()}.json").read_text())
            self.assertEqual(registration["port"], port)
            self.assertEqual(registration["protocol"], bridge.PROTOCOL_VERSION)
            self.assertEqual(registration["bridge_version"], server.__version__)
            self.assertGreaterEqual(len(registration["session"]), 32)
            with self.assertRaisesRegex(RuntimeError, "already started"):
                bridge.start()
            self.assertEqual(server.send_request(
                "execute_python", {"code": "result = args['a'] * 2", "args": {"a": 21}},
                port, registration["session"], timeout=5,
            ), {"ok": True, "result": 42})
            with self.assertRaisesRegex(ValueError, "Unauthenticated"):
                raise ValueError(server.send_request(
                    "execute_python", {"code": "result = 1"}, port, "wrong", timeout=5)["error"])
            with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                raw.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"Unauthenticated", raw.recv(65536))
            thread = bridge._server["thread"]
            bridge.stop()
            self.assertIsNone(bridge._instance)
            self.assertFalse(thread.is_alive())
            self.assertFalse((Path(folder) / "reg" / f"{os.getpid()}.json").exists())
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()

    def test_code_file_and_fresh_scope(self):
        result = execute(code="x = args['x']; print('hello'); result = x + 1", args={"x": 4})
        self.assertEqual(result, {"ok": True, "result": 5, "stdout": "hello\n"})
        self.assertFalse(execute(code="result = x")["ok"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "script.py"
            path.write_text("result = args['value']", encoding="utf-8")
            self.assertEqual(execute(script_path=str(path), args={"value": "è"})["result"], "è")
        self.assertFalse(execute(code="result = 1", script_path="x.py")["ok"])
        self.assertFalse(execute(script_path="relative.py")["ok"])

    def test_undo_chunk_wraps_script_and_closes_on_error(self):
        cmds = SimpleNamespace(undoInfo=Mock())
        with patch.dict(sys.modules, {"maya": SimpleNamespace(cmds=cmds), "maya.cmds": cmds}):
            self.assertEqual(execute(code="result = 2", undo_chunk=True)["result"], 2)
            self.assertFalse(execute(code="raise ValueError('x')", undo_chunk=True)["ok"])
        self.assertEqual([c.kwargs for c in cmds.undoInfo.call_args_list], [
            {"openChunk": True, "chunkName": "MayaMCP"}, {"closeChunk": True},
            {"openChunk": True, "chunkName": "MayaMCP"}, {"closeChunk": True},
        ])

    def test_errors_and_non_json_results(self):
        for code in ("raise ValueError('bad')", "raise SystemExit(1)", "result ="):
            with self.subTest(code=code):
                result = execute(code=code)
                self.assertFalse(result["ok"])
                self.assertIn("error", result)
                self.assertNotIn("script_completed", result)
        for code in ("print('kept'); result = float('nan')", "print('kept'); result = {1, 2}"):
            with self.subTest(code=code):
                result = execute(code=code)
                self.assertFalse(result["ok"])
                self.assertTrue(result["script_completed"])
                self.assertIn("ResultNotSerializable", result["error"])
                self.assertEqual(result["stdout"], "kept\n")
                self.assertTrue(result["result_repr"])
        self.assertFalse(json.loads(bridge.dispatch('{"version":999}'))["ok"])

    def test_large_outputs_are_retrievable_and_cleaned_up(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile, "tempdir", folder):
            result = execute(code="print('z' * 5000); result = 'x' * 20000")
            self.assertLess(len(json.dumps(result)), bridge.INLINE_LIMIT)
            full = json.loads(Path(result["output_file"]).read_text(encoding="utf-8"))
            self.assertEqual(full["result"], "x" * 20000)
            self.assertTrue(full["stdout_truncated"])
            self.assertEqual(Path(full["stdout_file"]).read_text(encoding="utf-8"), "z" * 5000 + "\n")
            unrelated = Path(folder) / "keep.txt"
            unrelated.write_text("x")
            self.assertEqual(bridge._cleanup_outputs(), 0)
            self.assertEqual(bridge._cleanup_outputs(now=time.time() + bridge.OUTPUT_MAX_AGE + 60), 2)
            self.assertFalse(Path(result["output_file"]).exists())
            self.assertTrue(unrelated.exists())

    def test_command_roundtrip_and_single_execution_on_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "count.txt"
            code = "from pathlib import Path\np = Path(args['path'])\nwith p.open('a') as f: f.write('once')\nraise ValueError('stop')"
            line = server.encode_request("execute_python", {"code": code, "args": {"path": str(path)}}, None)
            self.assertEqual(line.count(b"\n"), 1)
            self.assertFalse(run_line(line)["ok"])
            self.assertEqual(path.read_text(), "once")

    def test_one_socket_fragmented_response_and_no_retry(self):
        with patch.object(server.socket, "create_connection") as connect:
            client = connect.return_value.__enter__.return_value
            client.recv.side_effect = [b'{"ok":true,', b'"result":3}\n']
            self.assertEqual(server.request("execute_python", {"code": "result=3"})["result"], 3)
            connect.assert_called_once()
            client.sendall.assert_called_once()
        with patch.object(server.socket, "create_connection", side_effect=TimeoutError) as connect:
            self.assertTrue(server.call("execute_python", {"code": "result=3"}).isError)
            connect.assert_called_once()

    def test_maya_execution_error_preserves_diagnostic_without_retry(self):
        with patch.object(server.socket, "create_connection") as connect:
            client = connect.return_value.__enter__.return_value
            client.recv.return_value = b"ModuleNotFoundError: No module named 'maya_mcp_bridge'\n"
            result = server.call("execute_python", {"code": "result=3"})
            self.assertTrue(result.isError)
            self.assertIn("No module named 'maya_mcp_bridge'", result.content[0].text)
            connect.assert_called_once()
            client.sendall.assert_called_once()

    def test_capture_returns_native_image_and_removes_file(self):
        paths = []
        def capture(operation, arguments):
            path = Path(arguments["path"])
            paths.append(path)
            path.write_bytes(b"\xff\xd8test\xff\xd9")
            return {"ok": True, "result": None}
        with patch.object(server, "request", side_effect=capture):
            result = server.call("capture_viewport", {})
        self.assertEqual(result.content[0].type, "image")
        self.assertFalse(paths[0].exists())

    def test_capture_camera_is_restored_after_failure(self):
        cmds = SimpleNamespace(
            getPanel=Mock(return_value=["modelPanel4"]), objExists=Mock(return_value=True),
            nodeType=Mock(return_value="transform"), listRelatives=Mock(return_value=["|cam|camShape"]),
            modelPanel=Mock(return_value="persp"), currentTime=Mock(return_value=1.0),
            undoInfo=Mock(return_value=True),
            playblast=Mock(side_effect=RuntimeError("playblast failed")),
        )
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(sys.modules, {"maya": SimpleNamespace(cmds=cmds), "maya.cmds": cmds}), \
                self.assertRaisesRegex(RuntimeError, "playblast failed"):
            bridge.capture_viewport(str(Path(folder) / "v.jpg"), panel="modelPanel4", camera="cam")
        self.assertEqual(cmds.modelPanel.call_args_list[-1].kwargs, {"edit": True, "camera": "persp"})
        self.assertEqual(cmds.undoInfo.call_args_list[-1].kwargs, {"stateWithoutFlush": True})


class DiscoveryTests(unittest.TestCase):
    def test_bad_and_stale_registrations_do_not_break_discovery(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(instances, "registry_directory", return_value=Path(folder)):
            good = {"pid": 11, "port": 50011, "session": "s", "protocol": 3}
            (Path(folder) / "11.json").write_text(json.dumps(good))
            (Path(folder) / "12.json").write_text("{broken")
            (Path(folder) / "13.json").write_text(json.dumps({**good, "pid": 13}))
            (Path(folder) / "14.json").write_text(json.dumps({**good, "pid": 14, "protocol": 2}))
            (Path(folder) / "15.json").write_text(json.dumps({**good, "pid": 15}))

            def alive(pid):
                if pid == 15:
                    raise OSError("query failed")
                return pid != 13
            issues = []
            with patch.object(instances, "process_alive", side_effect=alive):
                found = instances.discover(protocol=3, issues=issues)
            self.assertEqual(found, [good])
            self.assertFalse((Path(folder) / "13.json").exists())
            self.assertEqual(len(issues), 3)
            self.assertTrue(any("bridge protocol 2 differs from server protocol 3" in issue
                                for issue in issues))

    def test_diagnostics_includes_legacy_bridges_without_exposing_credentials(self):
        version = server.__version__
        protocol = server.PROTOCOL_VERSION
        current = {"pid": 10, "protocol": protocol, "bridge_version": version,
                   "port": 50123, "session": "secret"}
        entries = [current, {**current, "pid": 11, "bridge_version": "1.0.0"},
                   {"pid": 12, "protocol": protocol}, {"pid": 13, "protocol": protocol - 1}]
        with patch.object(instances, "discover", return_value=entries) as discover, \
                patch.object(server.socket, "create_connection") as connect:
            info = server.diagnostics()
        connect.assert_not_called()
        discover.assert_called_once_with(issues=[])
        self.assertEqual(info["server_version"], version)
        self.assertEqual(info["protocol"], protocol)
        self.assertEqual(info["bridges"][0], {"maya_pid": 10, "bridge_version": version,
                                             "protocol": protocol, "status": "match"})
        self.assertEqual([item["status"] for item in info["bridges"]],
                         ["match", "version_mismatch", "unknown_version", "protocol_mismatch"])
        self.assertIsNone(info["bridges"][3]["bridge_version"])

    def test_current_process_is_alive(self):
        self.assertTrue(instances.process_alive(os.getpid()))


if __name__ == "__main__":
    unittest.main()
