"""Author-produced files run through the real Harness and declare their own score."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from reliability_benchmark.cli import main
from reliability_benchmark.scoring import score
from reliability_harness.environment import Environment
from reliability_harness.evaluation import replay


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"value":7}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DeclaredScoring(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        server = HTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.template = self.root / "site.yaml"
        self.template.write_text(json.dumps({
            "adapter": "linux", "operation_adapter": "http",
            "launch": {"endpoint": f"http://127.0.0.1:{server.server_port}"},
            "ready": {"path": "/", "timeout": 5},
        }), encoding="utf-8")

    def document(self, case_id):
        return {"schema_version": 1, "id": case_id, "engine_policy": "require_ready",
                "tasks": {"read": {"operation_id": "harness.net.http_request",
                                   "arguments": {"method": "GET", "path": "/"}}},
                "flow": "read", "criteria": {
                    "accepted": {"eq": [{"ref": "/runs/read/0/output/status_code"}, 200]},
                    "value": {"eq": [{"ref": "/runs/read/0/output/body/value"}, 7]},
                }}

    def write(self, document, filename):
        path = self.root / filename
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def invoke(self, command, *files, output=None):
        args = [command, *map(str, files), "--template", str(self.template)]
        if output is not None:
            args.extend(["--output-dir", str(output)])
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = main(args)
        return status, stdout.getvalue(), stderr.getvalue()

    def execute(self, *files):
        output = self.root / "results"
        status, stdout, stderr = self.invoke("run", *files, output=output)
        self.assertEqual(status, 0, stdout + stderr)
        session = json.loads((output / "session.json").read_text())
        results = [json.loads((output / row["result"]).read_text()) for row in session["runs"]]
        for result in results:
            self.assertEqual(result, replay(result))
        return output, session, results, json.loads((output / "score.json").read_text())

    def test_ordinary_files_score_whole_verdict_true_false_and_missing(self):
        good = self.document("new-ordinary")
        bad = deepcopy(good)
        bad["id"] = "same-http-200-wrong-value"
        bad["criteria"]["value"]["eq"][1] = 8
        missing = deepcopy(good)
        missing["id"] = "missing-observation"
        missing["criteria"]["value"]["eq"][0]["ref"] = "/runs/read/0/output/body/absent"
        files = [self.write(doc, f"{i}.yaml") for i, doc in enumerate((good, bad, missing))]
        self.assertEqual(self.invoke("validate", *files)[0], 0)
        _, _, results, summary = self.execute(*files)
        self.assertEqual([r["verdict"] for r in results], [True, False, None])
        self.assertTrue(all(r["record"]["runs"]["read"][0]["output"]["status_code"] == 200 for r in results))
        self.assertEqual(summary, {"total": 3, "passed": 1, "failed": 1,
                                   "undetermined": 1, "score": 1 / 3})

    def test_multi_item_files_repeat_and_rename_without_registration(self):
        document = self.document("brand-new-author-case")
        document["criteria"]["value"]["eq"][1] = 8
        document["criteria"]["missing"] = {"eq": [{"ref": "/runs/read/0/output/body/absent"}, 7]}
        document["metadata"] = {"scoring": {"criteria": ["accepted", "value", "missing"]}}
        original = self.write(document, "author.yaml")
        renamed = deepcopy(document)
        renamed["id"] = "a-completely-different-id"
        second = self.write(renamed, "renamed.yaml")
        self.assertEqual(self.invoke("validate", original, second)[0], 0)
        output, session, results, summary = self.execute(original, original, second)
        self.assertEqual((summary["total"], summary["passed"], summary["failed"], summary["undetermined"]),
                         (9, 3, 3, 3))
        self.assertEqual([item["points"] for item in summary["items"]], [1, 0, 0] * 3)
        self.assertEqual([result["record"]["case_id"] for result in results],
                         [document["id"], document["id"], renamed["id"]])
        self.assertTrue(all(result["record"]["metadata"] == document["metadata"] for result in results))
        original.unlink()
        second.unlink()
        self.assertEqual(score(session, output), summary)

    def test_unselected_criterion_does_not_add_a_point_or_gate_selected_items(self):
        document = self.document("selected-only")
        document["criteria"]["value"]["eq"][1] = 8
        document["metadata"] = {"scoring": {"criteria": ["accepted"]}}
        _, _, results, summary = self.execute(self.write(document, "selected.yaml"))
        self.assertIs(results[0]["verdict"], False)
        self.assertEqual((summary["total"], summary["passed"], summary["score"]), (1, 1, 1))
        self.assertEqual(summary["items"][0]["criterion"], "accepted")

    def test_catalog_id_and_external_file_can_be_mixed(self):
        installed = self.write(self.document("installed-example"), "installed.yaml")
        external = self.write(self.document("external-example"), "external.yaml")
        with patch("reliability_benchmark.cli.cases", return_value={"installed-example": installed}):
            self.assertEqual(self.invoke("validate", "installed-example", external)[0], 0)
            _, _, results, summary = self.execute("installed-example", external)
        self.assertEqual([r["record"]["case_id"] for r in results], ["installed-example", "external-example"])
        self.assertEqual((summary["total"], summary["passed"]), (2, 2))

    def test_invalid_scoring_is_rejected_before_environment_initialization(self):
        invalid = [None, {}, {"criteria": []}, {"criteria": ["accepted", "accepted"]},
                   {"criteria": [42]}, {"criteria": "accepted"}, {"criteria": ["not_declared"]},
                   {"criteria": ["accepted"], "points": 2}]
        good = self.write(self.document("valid-first"), "good.yaml")
        for index, declaration in enumerate(invalid):
            with self.subTest(declaration=declaration):
                document = self.document("bad-scoring")
                document["metadata"] = {"scoring": declaration}
                bad = self.write(document, "bad.yaml")
                with patch.object(Environment, "initialize") as initialize:
                    self.assertEqual(self.invoke("validate", good, bad)[0], 1)
                    self.assertEqual(self.invoke("run", good, bad, output=self.root / f"bad-{index}")[0], 1)
                initialize.assert_not_called()
                self.assertFalse((self.root / f"bad-{index}" / "score.json").exists())

    def test_validate_still_uses_harness_operation_binding(self):
        document = self.document("bad-operation")
        document["tasks"]["read"]["operation_id"] = "unknown.operation"
        status, _, error = self.invoke("validate", self.write(document, "bad-operation.yaml"))
        self.assertEqual(status, 1)
        self.assertIn("unknown operation", error)
