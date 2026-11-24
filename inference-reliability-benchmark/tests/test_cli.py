import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reliability_benchmark.cli import cases, main
from reliability_benchmark.scoring import score, scored_criteria
from reliability_harness.formats import read_yaml


class SuiteCLI(unittest.TestCase):
    def submit(self, case_ids, verdicts, template=None):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            if template:
                template = str(directory / template)
                Path(template).write_text(json.dumps({"adapter": "linux", "operation_adapter": "http",
                                                      "launch": {"endpoint": "http://127.0.0.1:1"}}),
                                          encoding="utf-8")

            def complete(options):
                paths = [Path(options[i + 1]) for i, token in enumerate(options) if token == "--case"]
                selected = [path.stem for path in paths]
                self.assertEqual(selected, case_ids or sorted(cases()))
                if template:
                    self.assertEqual(options.count("--template"), 1)
                    self.assertEqual(options[options.index("--template") + 1], template)
                else:
                    self.assertNotIn("--template", options)
                rows = []
                for index, (path, verdict) in enumerate(zip(paths, verdicts)):
                    plan, _ = read_yaml(path)
                    filename = f"{index}.json"
                    rows.append({"verdict": verdict, "result": filename})
                    record = {"case_id": plan["id"], "criteria": plan["criteria"],
                              "metadata": plan.get("metadata", {}), "criterion_results": {
                                  key: {"value": verdict} for key in plan["criteria"]}}
                    (directory / filename).write_text(json.dumps({"record": record, "verdict": verdict}),
                                                     encoding="utf-8")
                (directory / "session.json").write_text(json.dumps({"runs": rows}), encoding="utf-8")
                return 0

            args = ["run", *case_ids, "--output-dir", tmp]
            if template:
                args.extend(["--template", template])
            with patch("reliability_harness.cli.main", side_effect=complete):
                self.assertEqual(main(args), 0)
            return json.loads((directory / "score.json").read_text(encoding="utf-8"))

    def test_default_submits_all_packaged_cases(self):
        summary = self.submit([], [True] * len(cases()))
        self.assertEqual(summary["score"], 1)
        self.assertEqual(len(cases()), 25)
        self.assertEqual(summary["total"], 42)

    def test_repeats_and_missing_outputs_stay_in_denominator(self):
        ids = ["stream-explicit-cancel", "fault-kill-noft-native-inflight", "stream-explicit-cancel"]
        score = self.submit(ids, [True, None, False], "site.yaml")
        self.assertEqual(score, {"total": 3, "passed": 1, "failed": 1, "undetermined": 1, "score": 1 / 3})

    def test_failed_session_has_no_partial_score(self):
        with TemporaryDirectory() as tmp, patch("reliability_harness.cli.main", return_value=1):
            self.assertEqual(main(["run", "--output-dir", tmp]), 1)
            self.assertFalse((Path(tmp) / "score.json").exists())

    def test_sustained_items_score_independently_and_missing_items_earn_zero(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plan, _ = read_yaml(cases()["sustained-load-stability"])
            self.assertEqual(len(scored_criteria(plan)), 18)
            (directory / "result.json").write_text(json.dumps({"record": {
                "case_id": plan["id"], "criteria": plan["criteria"], "metadata": plan["metadata"],
                "criterion_results": {
                "host_memory": {"value": True}, "cpu": {"value": False}, "tasks": {"value": None},
            }}, "verdict": False}), encoding="utf-8")
            summary = score({"runs": [{"verdict": False, "result": "result.json"}]}, directory)
            self.assertEqual(summary["total"], 18)
            self.assertEqual(summary["passed"], 1)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["undetermined"], 16)
            self.assertEqual(summary["score"], 1 / 18)
