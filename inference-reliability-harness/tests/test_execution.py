import asyncio
from copy import deepcopy
import json
from pathlib import Path
from time import sleep
import unittest

from reliability_harness import evaluation
from reliability_harness.execution import HandleTable, execute
from reliability_harness.formats import validators
from reliability_harness.operations import Registry
from reliability_harness.planning import build


FIXTURES = Path(__file__).resolve().parents[1] / "doc" / "fixtures"


class CollectionPredicateTests(unittest.TestCase):
    def test_boolean_null_and_number_of_outputs_during_replay(self):
        record = {"record_version": 1, "runs": {}, "rounds": {}, "error": None,
                  "criteria": {"measured": {"jq": "false"}, "missing": {"jq": ".runs.absent"},
                               "empty": {"jq": "empty"}, "multiple": {"jq": "true, false"},
                               "not_boolean": {"jq": "1"}}}
        result = evaluation.replay({"record": record, "verdict": None})
        self.assertIs(result["verdict"], False)
        self.assertEqual({name: item["value"] for name, item in result["record"]["criterion_results"].items()},
                         {"measured": False, "missing": None, "empty": None, "multiple": None, "not_boolean": None})


def ref(path):
    return {"ref": path}


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = Registry()
        self.bindings = {}
        self.tasks = {}
        self.trace = []
        self.target = object()

    def bind(self, name, handler, *, arguments=None, inputs=None, outputs=None, **settings):
        operation = "fixture." + name
        self.registry.add(operation, inputs or {"type": "object"}, outputs or {},
                          "test fixture", handler, kind="mock", implementation_id=operation + ".v1")
        self.bindings[operation] = self.registry.resolve(operation)
        self.tasks[name] = {"operation_id": operation, "arguments": arguments or {}, **settings}

    def series(self, name, values, **settings):
        items = iter(values)

        async def handler(args, ctx):
            self.assertIs(ctx.target, self.target)
            self.trace.append((name, deepcopy(args)))
            value = next(items)
            if isinstance(value, Exception):
                raise value
            return value
        self.bind(name, handler, **settings)

    async def run_flow(self, flow, *, criteria=None, handles=None):
        plan = {"id": "case", "flow": flow, "tasks": self.tasks, "criteria": criteria or {"ok": True}}
        record = await execute(plan, self.bindings, self.target, handles=handles)
        verdict = evaluation.evaluate(plan["criteria"], record)
        result = {"record": record, "verdict": verdict}
        validators()["result"].validate(result)
        return result

    async def test_predecessors_release_independently_and_join_waits_for_all(self):
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def run_a(args, ctx):
            await waiting.wait()
            self.trace.append("a")
            return True

        async def run_b(args, ctx):
            waiting.set()
            await release.wait()
            self.trace.append("b")
            return False

        async def run_c(args, ctx):
            self.assertEqual(args, {"a": True, "b_runs": []})
            self.trace.append("c")
            release.set()

        self.bind("a", run_a)
        self.bind("b", run_b)
        self.bind("c", run_c, arguments={"a": ref("/current/a/output"), "b_runs": ref("/runs/b")})
        self.series("joined", [None])
        result = await asyncio.wait_for(self.run_flow([
            {"parallel": {"a": {"run": "a"}, "b": {"run": "b"}, "c": {"run": "c", "needs": ["a"]}}},
            "joined",
        ]), timeout=2)
        self.assertEqual(self.trace, ["a", "c", "b", ("joined", {})])
        self.assertIsNone(result["record"]["error"])

    async def test_unordered_writes_sorted_by_path_and_ambiguity_is_lazy(self):
        for later in ("A", "B"):
            with self.subTest(later=later):
                self.setUp()
                signals = {name: asyncio.Event() for name in ("A", "B")}
                for name in signals:
                    async def mark(args, ctx, name=name):
                        return name
                    self.bind(name, mark)

                async def shared(args, ctx):
                    name = args["name"]
                    if name == later:
                        await signals[name].wait()
                    else:
                        signals[later].set()
                    self.trace.append(name)
                    return name

                # Each branch obtains its private marker via the shared task "tag".
                async def tag(args, ctx):
                    return "A" if args["a"] else "B"
                self.bind("tag", tag, arguments={"a": ref("/runs/A")})
                self.bind("write", shared, arguments={"name": ref("/current/tag/output")})
                self.series("probe", [], arguments={"v": ref("/current/write/output")})
                branches = {name: {"run": [name, "tag", "write"]} for name in signals}
                result = await self.run_flow([{"parallel": branches}, "probe"])
                runs = result["record"]["runs"]
                self.assertEqual(self.trace[-1], later)
                self.assertEqual([run["output"] for run in runs["write"]], ["A", "B"])
                self.assertEqual(runs["probe"][0]["error"]["code"], "reference_ambiguous")
                self.assertEqual(runs["probe"][0]["attempts"], [])
                self.assertNotIn("arguments", runs["probe"][0])

    async def test_diamond_merges_latest_causal_write_only(self):
        self.series("writer", [1, 2])
        self.series("probe", [True], arguments={"v": ref("/current/writer/output"),
                                                "seen": ref("/runs/writer")})
        result = await self.run_flow([{"parallel": {
            "a": {"run": "writer"}, "b": {"run": "writer", "needs": ["a"]},
            "c": {"run": {"if": False, "then": "writer"}, "needs": ["a"]},
            "d": {"run": "probe", "needs": ["b", "c"]},
        }}])
        self.assertIsNone(result["record"]["error"])
        args = self.trace[-1][1]
        self.assertEqual(args["v"], 2)
        self.assertEqual([r["output"] for r in args["seen"]], [1, 2])

    async def test_for_each_uses_observed_order_and_restores_outer_item(self):
        self.series("discover", [[{"id": 81, "members": [7, None]}, {"id": 13, "members": []}]])

        async def echo(args, ctx):
            return args["v"]

        self.bind("member", echo, arguments={"v": ref("/item")})
        self.bind("group_id", echo, arguments={"v": ref("/item/id")})
        result = await self.run_flow(["discover", {"for_each": {"in": ref("/current/discover/output"), "do": [
            {"for_each": {"in": ref("/item/members"), "do": {"parallel": {"probe": {"run": "member"}}}}},
            "group_id",
        ]}}], criteria={"two_groups": {"eq": [{"count": ref("/rounds/group_id")}, 2]}})
        self.assertEqual(result["record"]["rounds"], {"member": [[7, None], []], "group_id": [81, 13]})
        members = result["record"]["runs"]["member"]
        self.assertEqual([r["arguments"] for r in members], [{"v": 7}, {"v": None}])
        self.assertEqual(members[1]["flow_path"], [["sequence", 1], ["for_each", 0], ["sequence", 0],
                                                  ["for_each", 1], ["parallel", "probe"]])
        self.assertIs(result["verdict"], True)
        self.assertEqual(evaluation.replay(result), result)

    async def test_for_each_invalid_source_stops_before_its_body(self):
        for value in (None, {}, 1, "text"):
            with self.subTest(value=value):
                self.setUp()
                self.series("discover", [value])
                self.series("probe", [])
                record = (await self.run_flow(["discover", {"for_each": {
                    "in": ref("/current/discover/output"), "do": "probe"}}]))["record"]
                self.assertEqual(record["error"]["code"], "iteration_unresolved")
                self.assertEqual(record["error"]["flow_path"], [["sequence", 1]])
                self.assertEqual(record["runs"]["probe"], [])

    async def test_nested_round_slots_zero_skipped_and_duplicate_sites(self):
        self.series("gate", [False, True, True])
        self.series("sample", [2, 3, 5, 7])
        self.series("missing", [])
        flow = {"repeat": {"count": 3, "do": [
            "gate", {"if": ref("/current/gate/output"), "then": [
                {"repeat": {"count": 1, "do": ["sample", "sample"]}},
                {"repeat": {"count": 0, "do": "missing"}},
            ]},
        ]}}
        record = (await self.run_flow(flow))["record"]
        sample = "/flow/repeat/do/1/then/0/repeat/do/"
        self.assertEqual(record["rounds"], {"gate": [False, True, True],
                        sample + "0": [None, [2], [5]], sample + "1": [None, [3], [7]],
                        "missing": [None, [], []]})
        expr = {"eq": [ref("/rounds/" + (sample + "1").replace("/", "~1") + "/2/0"), 7]}
        self.assertTrue(evaluation.evaluate({"last": expr}, record))

    async def test_repeat_until_and_reset_of_current_across_rounds(self):
        self.series("x", [0, 1, 2])
        self.series("probe", [None] * 3, arguments={"x": ref("/current/x/output")})
        body = ["probe", "x"]
        result = await self.run_flow([
            "x", {"repeat": {"until": {"ge": [ref("/current/x/output"), 2]}, "do": body}}, "probe",
        ])
        self.assertEqual([args["x"] for n, args in self.trace if n == "probe"], [0, 0, 0])
        self.assertEqual(result["record"]["rounds"]["x"], [1, 2])

    async def test_retry_in_second_round_keeps_one_instance_and_one_slot(self):
        self.series("sample", [1, OSError("temporary"), 2], retries=1)
        self.series("reader", [True, True], arguments={"value": ref("/current/sample/output")})
        record = (await self.run_flow({"repeat": {"count": 2, "do": ["sample", "reader"]}}))["record"]
        first, second = record["runs"]["sample"]
        self.assertNotEqual(first["execution_id"], second["execution_id"])
        self.assertEqual([len(r["attempts"]) for r in (first, second)], [1, 2])
        self.assertEqual(record["rounds"]["sample"], [1, 2])
        self.assertEqual(self.trace, [("sample", {}), ("reader", {"value": 1}),
                                      ("sample", {}), ("sample", {}), ("reader", {"value": 2})])

    async def test_parallel_round_views_publish_only_dependency_visible_values(self):
        ready = asyncio.Event()

        async def left(args, ctx):
            self.assertEqual(args["sibling"], [None])
            return 4

        async def signal(args, ctx):
            ready.set()

        async def wait(args, ctx):
            await ready.wait()

        async def right(args, ctx):
            self.assertEqual(args["left"], [None])
            return 9

        self.bind("left", left, arguments={"sibling": ref("/rounds/right")})
        self.bind("signal", signal)
        self.bind("wait", wait)
        self.bind("right", right, arguments={"left": ref("/rounds/left")})
        branches = {"A": {"run": ["left", "signal"]}, "B": {"run": ["wait", "right"]}}
        record = (await self.run_flow({"repeat": {"count": 1, "do": {"parallel": branches}}}))["record"]
        self.assertIsNone(record["error"])
        self.assertEqual((record["rounds"]["left"], record["rounds"]["right"]), ([4], [9]))

    async def test_control_errors_point_to_node_and_stop_reserves_entered_slots_only(self):
        self.series("x", [1, 2])
        self.series("skipped", [])
        ctrl = {"if": ref("/current/skipped/output"), "then": "skipped"}
        body = ["x", {"parallel": {"branch": {"run": ctrl}}}, "skipped"]
        result = await self.run_flow({"repeat": {"count": 2, "do": body}})
        error = result["record"]["error"]
        self.assertEqual(error["code"], "condition_unresolved")
        self.assertEqual(error["flow_path"], [["repeat", 0], ["sequence", 1], ["parallel", "branch"]])
        self.assertNotIn("execution_id", error)
        self.assertEqual(result["record"]["rounds"]["x"], [1])
        self.assertTrue(all(v == [None] for k, v in result["record"]["rounds"].items() if k != "x"))
        result = await self.run_flow({"repeat": {"until": False, "max": 1, "do": "x"}})
        self.assertEqual(result["record"]["error"]["code"], "repeat_limit")
        self.assertEqual(result["record"]["error"]["flow_path"], [])

    async def test_stop_settles_inflight_retries_and_skips_recovery(self):
        started, failing = asyncio.Event(), asyncio.Event()

        async def fail(args, ctx):
            await started.wait()
            failing.set()
            raise ValueError("primary")

        async def retry(args, ctx):
            self.trace.append(list(args["v"]))
            args["v"].append(4)
            if len(self.trace) == 1:
                started.set()
                await failing.wait()
                raise ValueError("retry")
            return False

        self.bind("fail", fail)
        self.bind("retry", retry, retries=1, arguments={"v": [1]})
        self.series("recover", [])
        result = await self.run_flow({"parallel": {"x": {"run": "fail"},
                            "y": {"run": ["retry", "recover"]}}})
        record = result["record"]
        self.assertEqual(self.trace, [[1], [1]])
        self.assertEqual(record["error"]["execution_id"], record["runs"]["fail"][0]["execution_id"])
        run, = record["runs"]["retry"]
        self.assertIs(run["output"], False)
        self.assertEqual([a["status"] for a in run["attempts"]], ["error", "ok"])
        self.assertEqual(run["arguments"], {"v": [1]})
        self.assertEqual(record["runs"]["recover"], [])

    async def test_dynamic_argument_and_output_contract_errors(self):
        self.series("x", ["bad"])
        self.series("arg", [], inputs={"properties": {"x": {"type": "integer"}}},
                    arguments={"x": ref("/current/x/output")}, on_error="continue")
        self.series("out", [True, {"x": float("inf")}, (2,), {2: "v"}],
                    outputs={"type": "object"}, retries=3, on_error="continue")
        self.series("missing", [], arguments={"a": ref("/current/out/output")})
        record = (await self.run_flow(["x", "arg", "out", "missing"]))["record"]
        arg, = record["runs"]["arg"]
        self.assertEqual(arg["error"]["code"], "invalid_arguments")
        self.assertEqual(arg["attempts"], [])
        self.assertEqual(arg["arguments"], {"x": "bad"})
        out, = record["runs"]["out"]
        self.assertEqual([a["error"]["code"] for a in out["attempts"]], ["invalid_output"] * 4)
        self.assertEqual(record["error"]["code"], "reference_missing")
        self.assertEqual(record["runs"]["missing"][0]["attempts"], [])

    async def test_timeout_cannot_publish_late_output_or_handle(self):
        late = asyncio.Event()
        attempts = []

        async def late_handler(args, ctx):
            attempts.append(ctx)
            if len(attempts) == 1:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await late.wait()
                    with self.assertRaisesRegex(RuntimeError, "expired"):
                        ctx.handles.register("late", object(), lambda: None)
                    self.trace.append("discarded")
                    return 100
            late.set()
            await asyncio.sleep(0)
            return 1
        self.bind("read", late_handler, timeout=0.02, retries=1)
        record = (await self.run_flow("read"))["record"]
        run, = record["runs"]["read"]
        self.assertEqual([a["status"] for a in run["attempts"]], ["timeout", "ok"])
        self.assertEqual(run["output"], 1)
        self.assertEqual(self.trace, ["discarded"])
        self.assertNotIn("handle_errors", record)

    async def test_completion_timestamp_applies_when_timer_callback_itself_is_delayed(self):
        async def block(args, ctx):
            # A blocking handler delays the loop's timer and callback alike.
            sleep(0.015)
            return "late"
        self.bind("block", block, timeout=0.002)
        record = (await self.run_flow("block"))["record"]
        run, = record["runs"]["block"]
        self.assertEqual(run["attempts"][0]["status"], "timeout")
        self.assertNotIn("output", run)

    async def test_failed_close_is_retryable_and_preserves_task_error(self):
        table, active = HandleTable(), {"load": True}

        def close():
            if not self.trace:
                raise OSError("still active")
            active["load"] = False

        async def start(args, ctx):
            ctx.handles.register("load", active, close)
            return "load"

        async def stop(args, ctx):
            self.assertTrue(ctx.handles.get(args["id"])["load"])
            raise RuntimeError("task error")
        self.bind("start", start)
        self.bind("stop", stop, arguments={"id": ref("/current/start/output")})
        record = (await self.run_flow(["start", "stop"], handles=table))["record"]
        self.assertEqual(record["error"]["code"], "operation_error")
        self.assertEqual(record["handle_errors"][0]["handle_id"], "load")
        self.assertTrue(active["load"])
        self.assertEqual(await table.close_all(), record["handle_errors"])
        self.trace.append("allow")
        self.assertEqual(await table.close_all(), [])
        self.assertFalse(active["load"])

    async def test_rounds_and_stop_archives_replay_without_callbacks(self):
        self.series("gate", [False, True, True])
        self.series("sample_gb", [6, 8])
        self.series("read", [2])
        self.series("raise", [RuntimeError("fixture failure")])
        for fixture in ("rounds", "stop"):
            plan, bindings = build(FIXTURES / f"{fixture}.case.yaml", self.registry)
            rec = await execute(plan, bindings, self.target)
            result = {"record": rec, "verdict": evaluation.evaluate(plan["criteria"], rec)}
            validators()["result"].validate(result)
            expected = json.loads((FIXTURES / f"{fixture}.result.json").read_text())
            self.assertEqual(rec["rounds"], expected["record"]["rounds"])
            self.assertEqual(result["verdict"], expected["verdict"])
            for task, runs in rec["runs"].items():
                self.assertEqual([r["flow_path"] for r in runs],
                                 [r["flow_path"] for r in expected["record"]["runs"][task]])
            count = len(self.trace)
            self.assertEqual(evaluation.replay(result), result)
            if fixture == "rounds":
                rec["rounds"]["sample"] = [6, 8]
                self.assertIs(evaluation.replay(result)["verdict"], False)
            else:
                self.assertEqual(rec["error"]["execution_id"], rec["runs"]["last"][0]["execution_id"])
                self.assertIn("/runs/last/0/output", rec["criterion_results"]["last_ok"]["reason"])
            self.assertEqual(len(self.trace), count)


class EvaluationTests(unittest.TestCase):
    def test_threshold_missing_and_all_execution_stop_verdicts(self):
        within = {"le": [ref("/runs/read/0/output"), 2]}
        missing = ref("/runs/last/0/output")
        for run, criteria, expected in [
            ({"output": 2}, {"bound": within}, True),
            ({"output": 3}, {"bound": within}, False),
            ({}, {"bound": within}, None),
            ({"output": 2}, {"last": missing}, None),
            ({"output": 3}, {"last": missing, "bound": within}, False),
            ({"output": 2}, {"bound": within, "last": {"or": [missing, True]}}, True),
            ({"output": 2}, {"last": {"and": [missing, False]}}, False),
            ({"output": 2}, {"last": {"not": missing}}, None),
        ]:
            with self.subTest(criteria=criteria, run=run):
                record = {"record_version": 1, "runs": {"read": [run]}, "rounds": {},
                          "error": {"stage": "execution"}, "criteria": criteria}
                archived = {"record": record, "verdict": False}
                actual = evaluation.replay(archived)
                self.assertIs(actual["verdict"], expected)
                self.assertEqual(actual["record"]["criterion_results"].keys(), criteria.keys())
                self.assertNotIn("criterion_results", archived["record"])

    def test_json_equality_null_types_escaped_paths_and_array_indices(self):
        data = {"x/y": {"~": [True, 1, None]}, "lhs": [True, {"a": 0}],
                "rhs": [1, {"a": 0.0}]}
        self.assertTrue(evaluation.test({"eq": [ref("/x~1y/~0/2"), None]}, data))
        self.assertFalse(evaluation.test({"eq": [ref("/lhs"), ref("/rhs")]}, data))
        self.assertTrue(evaluation.test({"eq": [1, 1.0]}, data))
        for expr in [ref("/x~1y/~0/1"), {"lt": [True, 1]}, {"eq": [ref("/x~1y/~0/00"), 1]},
                     {"eq": [{"count": ref("/lhs/1")}, 1]}]:
            with self.assertRaises(evaluation.EvaluationError):
                evaluation.test(expr, data)
        for stage in ("planning", "environment"):
            self.assertIsNone(evaluation.evaluate(None, {"record_version": 1, "error": {"stage": stage}}))
        with self.assertRaisesRegex(ValueError, "record_version"):
            evaluation.replay({"record": {"record_version": 2, "criteria": {}}, "verdict": True})
