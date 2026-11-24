from dataclasses import replace
from importlib.resources import as_file
import asyncio
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from reliability_benchmark.cli import cases
from reliability_harness.api import default_registry
from reliability_harness.evaluation import evaluate
from reliability_harness.execution import execute
from reliability_harness.planning import build


ARCHIVE = Path(__file__).resolve().parents[1] / "validation/c3-stream/controlled/records.zip"
CASES = {
    "c3-01-short-exits-during-decode": "long_complete",
    "c3-02-long-input-short-output": "mixed_prompt_length",
    "c3-03-abort-one-of-three": "right_complete",
    "c3-04-close-one-connection": "witness_complete",
    "c3-05-invalid-sampling-isolation": "witness_complete",
    "c3-06-live-rid-collision": "collision_rejected",
    "c3-07-rid-reuse-after-abort": "new_complete",
    "c3-08-rid-reuse-after-length": "new_complete",
    "c3-09-batch-result-order": "first_ordered",
    "c3-10-repair-rejected-batch": "repair_ordered",
    "c3-11-short-finishes-before-long-abort": "abort_observed",
}


class StreamIsolation(unittest.TestCase):
    def test_packaged_criteria_against_controlled_http_records(self):
        self.assertEqual(set(CASES), {name for name in cases() if name.startswith("c3-")})
        with ZipFile(ARCHIVE) as archive:
            for case, decisive in CASES.items():
                with as_file(cases()[case]) as path:
                    plan, _ = build(path, default_registry())
                scenarios = {"positive": True, "negative": False}
                if decisive == "abort_observed":
                    scenarios["natural_first"] = None
                for scenario, expected in scenarios.items():
                    with self.subTest(case=case, scenario=scenario):
                        record = json.loads(archive.read(f"{case}/{scenario}.json"))["record"]
                        self.assertIs(evaluate(plan["criteria"], record), expected)
                        self.assertIs(record["criterion_results"][decisive]["value"], expected)

    def test_id_is_not_reused_before_observing_old_done(self):
        for case in ("c3-07-rid-reuse-after-abort", "c3-08-rid-reuse-after-length"):
            with self.subTest(case=case), ZipFile(ARCHIVE) as archive:
                runs = json.loads(archive.read(f"{case}/positive.json"))["record"]["runs"]
                with as_file(cases()[case]) as path:
                    plan, bindings = build(path, default_registry())

                def handler(task):
                    async def call(args, ctx):
                        output = runs[task][0]["output"]
                        return {**output, "done": False} if task == "old_end" else output
                    return call

                handlers = {"stream.start": handler("old"),
                            "stream.await_tokens": handler("old_live"),
                            "stream.abort": handler("cancel"),
                            "stream.collect": handler("old_end")}
                bindings = {name: replace(op, handler=handlers.get(name)) for name, op in bindings.items()}
                record = asyncio.run(execute(plan, bindings, None))
                self.assertIsNone(record["error"])
                self.assertEqual(record["runs"]["new"], [])
                self.assertIs(evaluate(plan["criteria"], record), False)

    def test_short_stream_without_done_prevents_cancel(self):
        case = "c3-11-short-finishes-before-long-abort"
        with ZipFile(ARCHIVE) as archive:
            runs = json.loads(archive.read(f"{case}/positive.json"))["record"]["runs"]
        with as_file(cases()[case]) as path:
            plan, bindings = build(path, default_registry())

        async def start(args, ctx):
            name = "short" if args["max_new_tokens"] == 4 else "long"
            return runs[name][0]["output"]

        async def await_tokens(args, ctx):
            return runs["long_live"][0]["output"]

        async def collect(args, ctx):
            self.assertEqual(args["handle_id"], runs["short"][0]["output"]["handle_id"])
            return {**runs["short_end"][0]["output"], "done": False}

        # Only allow the three operations that precede the short-stream guard.
        handlers = {"stream.start": start, "stream.await_tokens": await_tokens, "stream.collect": collect}
        bindings = {name: replace(op, handler=handlers.get(name)) for name, op in bindings.items()}
        record = asyncio.run(execute(plan, bindings, None))
        self.assertIsNone(record["error"])
        self.assertEqual(record["runs"]["cancel"], [])
        self.assertEqual(record["runs"]["long_end"], [])
        self.assertIs(evaluate(plan["criteria"], record), False)
        self.assertIs(record["criterion_results"]["short_complete"]["value"], False)
