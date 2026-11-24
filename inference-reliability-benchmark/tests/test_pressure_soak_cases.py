import asyncio
from copy import deepcopy
from dataclasses import replace
from importlib.resources import as_file
import unittest

from reliability_benchmark.cli import cases
from reliability_harness.api import default_registry
from reliability_harness.evaluation import evaluate
from reliability_harness.execution import execute
from reliability_harness.planning import build


IDS = ("c4-generation-resource-soak", "c4-disconnect-resource-soak")


async def controlled(case_id):
    with as_file(cases()[case_id]) as path:
        plan, bindings = build(path, default_registry())
    streams, active = {}, set()
    clock = 0

    async def start(args, ctx):
        rid = f"request-{len(streams)}"
        streams[rid] = args
        active.add(rid)
        return {"rid": rid, "handle_id": rid, "status_code": 200,
                "content_type": "text/event-stream", "error_body": None}

    async def observe(args, ctx):
        rid = args["handle_id"]
        budget = streams[rid]["max_new_tokens"]
        live = "min_tokens" in args
        if not live:
            active.remove(rid)
        return {"rid": rid, "rid_consistent": True, "completion_tokens": 8 if live else budget,
                "events": 2, "nonempty_text": True, "done": not live, "ended": not live,
                "finish_type": None if live else "length", "terminal_meta": None, "error": None,
                "dp_rank": None, "terminal_output_ids": None}

    async def close(args, ctx):
        active.remove(args["handle_id"])
        return args

    async def metrics(args, ctx):
        return {"monotonic_seconds": float(clock), **{
            key: [{"labels": 'dp="0"', "value": value}]
            for key, value in (("running", 8 if active else 0),
                               ("waiting", 4 if active else 0),
                               ("kv_used_ratio", .9 if active else 0))}}

    async def profile(args, ctx):
        return {"pgid": 100, "monotonic_seconds": float(clock), "rss_bytes": 100000,
                "fds": 10, "threads": 4, "processes": [{"pid": 100, "start_time": 20,
                                                       "rss_bytes": 100000, "fds": 10, "threads": 4}]}

    async def tick(args, ctx):
        nonlocal clock
        clock += 60
        return {"monotonic_seconds": float(clock)}

    async def sleep(args, ctx):
        await asyncio.sleep(0)

    handlers = {"stream.start": start, "stream.collect": observe, "stream.await_tokens": observe,
                "stream.close": close, "inference.metrics": metrics, "harness.process.sample": profile,
                "kernel.clock": tick, "kernel.sleep": sleep}
    bindings = {key: replace(op, handler=handlers[key], implementation={"id": f"fixture.{key}", "kind": "mock"})
                if key in handlers else op for key, op in bindings.items()}
    record = await execute(plan, bindings, None)
    return plan, record


class PressureAndSoak(unittest.TestCase):
    def setUp(self):
        self.records = {key: asyncio.run(controlled(key)) for key in IDS}

    def test_each_case_accepts_correct_behavior_and_rejects_one_wrong_fact(self):
        for case, (plan, record) in self.records.items():
            with self.subTest(case=case):
                self.assertIsNone(record["error"])
                self.assertIs(evaluate(plan["criteria"], record), True)
                broken = deepcopy(record)
                # Only an intermediate resource sample violates the budget; endpoints recover.
                broken["runs"]["profile"][0]["output"]["fds"] += 17
                decisive = "resource_budget"
                self.assertIs(evaluate(plan["criteria"], broken), False)
                self.assertIs(broken["criterion_results"][decisive]["value"], False)

    def test_duration_missing_sample_and_process_replacement(self):
        for case in IDS:
            plan, record = self.records[case]
            short = deepcopy(record)
            short["runs"]["tick"][-1]["output"]["monotonic_seconds"] -= 1
            self.assertIs(evaluate(plan["criteria"], short), False)
            self.assertIs(short["criterion_results"]["duration"]["value"], False)
            missing = deepcopy(record)
            missing["runs"]["profile"][0].pop("output")
            self.assertIs(evaluate(plan["criteria"], missing), None)
            replaced = deepcopy(record)
            replaced["runs"]["profile"][0]["output"]["processes"][0]["start_time"] += 1
            self.assertIs(evaluate(plan["criteria"], replaced), False)

