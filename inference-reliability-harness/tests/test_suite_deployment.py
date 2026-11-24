from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from reliability_harness import Harness, cli
from reliability_harness.api import default_registry
from reliability_harness.environment import Environment
from reliability_harness.evaluation import replay


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"feature":false}')

    def log_message(self, *args):
        pass


class SuiteTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.template = self.root / "site.yaml"
        self.dest = self.root / "results"

    def deploy(self, port, *, argv=None, adapter="http"):
        launch = {"endpoint": f"http://127.0.0.1:{port}"}
        if argv:
            launch["argv"] = argv
        config = {"adapter": "linux", "operation_adapter": adapter,
                  "launch": launch, "ready": {"path": "/", "timeout": 8}}
        self.template.write_text(json.dumps(config), encoding="utf-8")

    def attach_server(self, adapter="http"):
        server = HTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.deploy(server.server_port, adapter=adapter)

    def case(self, name, policy="require_ready", *, operation="harness.net.http_request",
             arguments=None, output="/body/feature", expected=False):
        if arguments is None:
            arguments = {"method": "GET", "path": "/"}
        case = {"schema_version": 1, "id": name, "engine_policy": policy,
                "tasks": {"read": {"operation_id": operation, "arguments": arguments}},
                "flow": "read", "criteria": {"observed": {
                    "eq": [{"ref": f"/runs/read/0/output{output}"}, expected]}}}
        file = self.root / f"{name}.yaml"
        file.write_text(json.dumps(case), encoding="utf-8")
        return file

    def run_suite(self, *cases):
        options = ["--template", str(self.template)]
        for case in cases:
            options.extend(["--case", str(case)])
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            status = cli.main(["run", *options, "--output-dir", str(self.dest)])
        return status, json.loads((self.dest / "session.json").read_text())

    def results(self, summary):
        records = []
        for row in summary["runs"]:
            saved = json.loads((self.dest / row["result"]).read_text())
            self.assertEqual(saved, replay(saved))
            self.assertEqual(saved["record"]["deployment"], summary["deployment"])
            records.append(saved["record"])
        return records

    def test_later_author_error_prevents_any_start(self):
        self.deploy(1)
        with patch.object(Environment, "initialize") as start:
            status, summary = self.run_suite(self.case("good"), self.case("bad", operation="typo"))
        self.assertEqual(status, 1)
        self.assertIn("unknown operation", summary["error"])
        self.assertEqual(summary["runs"], [])
        start.assert_not_called()

    def test_bundled_default_is_independent_of_working_directory(self):
        cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        Path("deploy").mkdir()
        Path("deploy/default.yaml").write_text("invalid: local shadow")
        env = Environment.from_file()
        self.assertTrue(env.launch["argv"])
        path = Path(env.deployment["template"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.parts[-4:], ("templates", "sglang", "local", "default.yaml"))
        self.assertEqual(env.deployment["sha256"], sha256(path.read_bytes()).hexdigest())
        with self.assertRaises(FileNotFoundError):
            Environment.from_file(self.root / "not-installed.yaml")
        builtin = default_registry("linux").resolve("ft.status")
        self.assertEqual(builtin.implementation, {"id": "sglang.ft.status", "kind": "real"})
        self.assertEqual(default_registry(operation_adapter="http").resolve("ft.status").implementation["kind"],
                         "unavailable")

    def test_case_cannot_select_template_through_python_api(self):
        self.attach_server()
        path = self.case("override")
        document = json.loads(path.read_text())
        document["engine_profile"] = "suitable-configuration"
        path.write_text(json.dumps(document))
        with Harness.start(self.template) as session:
            result = session.run(path)
        self.assertEqual(result["record"]["error"]["stage"], "planning")
        self.assertIn("engine_profile", result["record"]["error"]["message"])

    def test_explicit_template_and_standalone_record_capture_exact_input(self):
        self.attach_server()
        digest = sha256(self.template.read_bytes()).hexdigest()
        cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        # False is observable, restart is unavailable on a borrowed endpoint, then a
        # subsequent probe still runs against that endpoint.
        status, summary = self.run_suite(self.case("requires_feature", expected=True),
                                         self.case("fresh", "restart"), self.case("probe"))
        self.assertEqual(status, 0, summary)
        self.assertEqual(summary["deployment"], {"template": str(self.template), "sha256": digest})
        self.assertEqual([r["verdict"] for r in summary["runs"]], [False, None, True])
        records = self.results(summary)
        self.assertEqual(records[1]["error"]["stage"], "environment")
        self.assertEqual(records[1]["runs"], {})
        single = self.root / "single.json"
        with redirect_stdout(StringIO()):
            self.assertEqual(cli.main(["run", "--template", str(self.template), "--case", str(self.case("one")),
                                       "--output", str(single)]), 0)
        self.assertEqual(json.loads(single.read_text())["record"]["deployment"], summary["deployment"])

    def test_plugin_selected_by_field_and_unavailable_operation_is_observed(self):
        self.template = self.root / "looks-like-sglang.yaml"
        self.attach_server(adapter="suite-test-adapter")
        self.root.joinpath("suite_test_adapter.py").write_text(
            "async def status(args, ctx):\n"
            "    return {'id': args['dp_rank'], 'status': 'plugin-status'}\n"
            "def register(registry):\n"
            "    registry.bind('ft.status', status, implementation_id='test.status')\n")
        info = self.root / "suite_test_adapter-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Metadata-Version: 2.1\nName: suite-test-adapter\nVersion: 1.0\n")
        (info / "entry_points.txt").write_text(
            "[reliability_harness.adapters]\nsuite-test-adapter = suite_test_adapter:register\n")
        probe = self.case("probe", operation="ft.status", arguments={"dp_rank": 0},
                          output="/status", expected="plugin-status")
        missing = self.case("unimplemented", operation="rank.schedulers", arguments={}, output="/count", expected=4)
        with patch.object(sys, "path", [str(self.root), *sys.path]):
            status, summary = self.run_suite(missing, probe)
            with Harness.start(self.template) as session:
                self.assertTrue(session.run(probe)["verdict"])
            catalog = StringIO()
            with redirect_stdout(catalog):
                self.assertEqual(cli.main(["operations", "--template", str(self.template)]), 0)
            self.assertIn("test.status", catalog.getvalue())
        self.assertEqual(status, 0, summary)
        missing, probe = self.results(summary)
        self.assertEqual(missing["error"]["code"], "operation_error")
        unavailable, = missing["runs"]["read"]
        self.assertEqual(unavailable["implementation"]["kind"], "unavailable")
        self.assertNotIn("output", unavailable)
        self.assertEqual([r["verdict"] for r in summary["runs"]], [None, True])
        self.assertEqual(probe["runs"]["read"][0]["implementation"], {"id": "test.status", "kind": "real"})

    def test_next_case_reacquires_after_failed_restart_without_overlapping_groups(self):
        self.deploy(1, argv=["test-engine"])
        probe = self.case("probe", operation="kernel.value", arguments={"value": 1}, output="", expected=1)
        restart = self.case("fresh", "restart")
        env = Environment.from_file(self.template)
        starts, events = [], []

        async def start():
            self.assertIsNone(env.owned)
            starts.append(len(starts) + 1)
            events.append(("start", starts[-1]))
            if len(starts) == 2:
                raise RuntimeError("launch failed")
            env.target = env.owned = SimpleNamespace(pgid=starts[-1])
            return env.target

        async def release():
            env.target = None
            if env.owned:
                events.append(("release", env.owned.pgid))
                if len(events) == 2:
                    raise RuntimeError("old group still active")
                env.owned = None

        with patch.object(env, "_start", start), patch.object(env, "release", release), patch.object(env, "_wait_ready"):
            with Harness(env, default_registry()) as session:
                self.assertTrue(session.run(probe)["verdict"])
                self.assertIn("old group still active", session.run(restart)["record"]["error"]["message"])
                self.assertIn("launch failed", session.run(probe)["record"]["error"]["message"])
                self.assertTrue(session.run(probe)["verdict"])
                with patch.object(env, "_wait_ready", side_effect=TimeoutError("unhealthy")):
                    self.assertIn("unhealthy", session.run(probe)["record"]["error"]["message"])
                self.assertEqual(env.target.pgid, 3)
        self.assertEqual(events, [("start", 1), ("release", 1), ("release", 1),
                                  ("start", 2), ("start", 3), ("release", 3)])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux process groups")
    def test_reuse_restart_and_isolation_use_loaded_template_after_file_edit(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        program = """import json, os, sys
from http.server import HTTPServer, BaseHTTPRequestHandler
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({'setting': sys.argv[2], 'pid': os.getpid()}).encode())
HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
"""
        self.deploy(port, argv=[sys.executable, "-c", program, str(port), "submitted"])
        digest = sha256(self.template.read_bytes()).hexdigest()
        pids = []
        policies = ("restart", "require_ready", "restart", "isolated", "require_ready")
        with Harness.start(self.template) as session:
            self.template.write_text("file changed after launch")
            for i, policy in enumerate(policies):
                case = self.case(f"probe{i}", policy, output="/body/setting", expected="submitted")
                result = session.run(case)
                self.assertIs(result["verdict"], True, result)
                self.assertEqual(result["record"]["deployment"]["sha256"], digest)
                pids.append(result["record"]["runs"]["read"][0]["output"]["body"]["pid"])
        self.assertEqual(pids[0], pids[1])
        self.assertEqual(len(set(pids)), 4)
        events = [(e["event"], e["pgid"]) for e in session.environment.observations if e["event"] != "ready"]
        self.assertEqual(events, [(e, pid) for pid in (pids[0], *pids[2:]) for e in ("start", "release")])

