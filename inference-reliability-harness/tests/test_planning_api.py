import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from io import StringIO
import json
import tempfile
from threading import Event
import unittest
from pathlib import Path
from unittest.mock import patch

from reliability_harness import Harness
from reliability_harness import cli
from reliability_harness.environment import Environment
from reliability_harness.evaluation import replay
from reliability_harness.formats import DocumentError, read_yaml, validators
from reliability_harness.operations import Registry, object_schema, register_kernel
from reliability_harness.planning import build


class ObservableEnvironment:
    def __init__(self):
        self.calls = []

    async def initialize(self):
        self.calls.append("initialize")

    async def ensure(self, policy):
        self.calls.append(policy)
        return {}

    async def release(self):
        self.calls.append("release")


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.file = Path(self.directory.name, "case.yaml")
        self.registry = Registry()
        register_kernel(self.registry)

    def case(self, tasks, flow, criteria="{ok: true}"):
        self.file.write_text(f"schema_version: 1\nid: test\nengine_policy: restart\n"
                             f"tasks:\n{tasks}\nflow: {flow}\ncriteria: {criteria}\n", encoding="utf-8")
        return self.file

    def test_core_scalars_and_duplicate_key(self):
        self.file.write_text("ref: on\nactive: true\nnumber: 010\noctal: 0o10\n", encoding="utf-8")
        self.assertEqual(read_yaml(self.file)[0], {"ref": "on", "active": True, "number": 10, "octal": 8})
        self.file.write_text("retries: 0\nretries: 2\n", encoding="utf-8")
        with self.assertRaisesRegex(DocumentError, "duplicate key"):
            read_yaml(self.file)

    def test_invalid_nested_jq_rejected_before_dispatch(self):
        path = self.case("  t: {operation_id: kernel.value, arguments: {value: true}}",
                         "t", "{ok: {not: {jq: '[broken'}}}")
        with self.assertRaisesRegex(DocumentError, "/criteria/ok/not/jq"):
            build(path, self.registry)

    def test_operation_contract_survives_edits_to_input_export_and_other_bindings(self):
        schema = object_schema({"n": {"type": "integer"}})
        async def echo(args, ctx):
            return args
        self.registry.add("echo", schema, schema, "Return the supplied integer.", echo)
        self.registry.freeze()
        schema["properties"]["n"]["type"] = "boolean"
        export = next(op for op in self.registry.definitions() if op["operation_id"] == "echo")
        export["input_schema"]["required"].clear()
        export["implementation"]["kind"] = "mock"
        self.registry.resolve("echo").output_schema["properties"].clear()
        binding = self.registry.resolve("echo")
        self.assertIs(binding.handler, echo)
        self.assertEqual(binding.implementation, {"id": "echo", "kind": "real"})
        self.assertEqual(binding.input_schema, object_schema({"n": {"type": "integer"}}))
        self.assertEqual(binding.output_schema, binding.input_schema)

    def test_build_failure_cannot_restart_target(self):
        environment = ObservableEnvironment()
        cases = [
            ("  t: {operation_id: kernel.value, arguments: {value: 1}}\n  unused: {operation_id: absent}",
             "t", "unknown operation"),
            ("  t: {operation_id: kernel.value, arguments: {value: 1}}",
             "{parallel: {a: {run: t, needs: [b]}, b: {run: t, needs: [a]}}}", "cycle"),
            ("  t: {operation_id: kernel.value, arguments: {value: {ref: /current/missing/output}}}",
             "t", "unknown current"),
        ]
        with Harness(environment, self.registry) as session:
            for tasks, flow, reason in cases:
                record = session.run(self.case(tasks, flow))
                self.assertIsNone(record["verdict"])
                self.assertIn(reason, record["record"]["error"]["message"])
                self.assertEqual(record["record"]["runs"], {})
                validators()["result"].validate(record)
        self.assertEqual(environment.calls, ["initialize", "release"])

    def test_item_references_require_a_for_each_body_at_every_call_site(self):
        tasks = ("  items: {operation_id: kernel.value, arguments: {value: [17]}}\n"
                 "  t: {operation_id: kernel.value, arguments: {value: {ref: /item}}}")
        loop = "{for_each: {in: {ref: /current/items/output}, do: {if: {eq: [{ref: /item}, 17]}, then: t}}}"
        for flow, criteria in ((f"[items, {loop}, t]", "{ok: true}"),
                               (f"[items, {loop}]", "{ok: {eq: [{ref: /item}, 17]}}"),
                               ("{for_each: {in: {ref: /item}, do: t}}", "{ok: true}")):
            with self.subTest(flow=flow, criteria=criteria), self.assertRaisesRegex(DocumentError, "view 'item'"):
                build(self.case(tasks, flow, criteria), self.registry)
        with Harness(ObservableEnvironment(), self.registry) as session:
            result = session.run(self.case(tasks, f"[items, {loop}]", "{ok: {eq: [{ref: /rounds/t/0}, 17]}}"))
        self.assertIs(result["verdict"], True, result)

    def test_literal_sibling_of_reference_is_validated(self):
        async def handler(args, ctx):
            return args
        self.registry.add("probe", object_schema({"a": {"type":"integer"}, "b":{"type":"integer"}}),
                          {}, "return arguments", handler)
        self.case("  t: {operation_id: probe, arguments: {a: {ref: /current/t/output/a}, b: true}}", "t")
        with self.assertRaisesRegex(DocumentError, "/arguments/b"):
            build(self.file, self.registry)

    def test_real_kernel_call_and_saved_verdict(self):
        file = self.case("  t: {operation_id: kernel.value, arguments: {value: 0}}", "t",
                         "{observed: {eq: [{ref: /runs/t/0/output}, 1]}}")
        with Harness(ObservableEnvironment(), self.registry) as session:
            result = session.run(file)
        validators()["result"].validate(result)
        run, = result["record"]["runs"]["t"]
        self.assertEqual(run["attempts"], [{"status":"ok"}])
        self.assertEqual(run["output"], 0)
        self.assertIs(result["verdict"], False)

    def test_metadata_is_opaque_and_survives_archiving_and_replay(self):
        metadata = {"suite": {"items": ["observed"]}, "ref": "/not/a/runtime/reference"}
        for fail_environment in (False, True):
            with self.subTest(fail_environment=fail_environment):
                file = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t",
                                 "{observed: {eq: [{ref: /runs/t/0/output}, 1]}}")
                with file.open("a", encoding="utf-8") as stream:
                    stream.write("metadata: " + json.dumps(metadata) + "\n")
                environment = ObservableEnvironment()
                if fail_environment:
                    async def unavailable(policy):
                        raise OSError("target unavailable")
                    environment.ensure = unavailable
                with Harness(environment, self.registry) as session:
                    result = session.run(file)
                validators()["result"].validate(result)
                self.assertEqual(result["record"]["metadata"], metadata)
                restored = json.loads(json.dumps(result))
                self.assertEqual(replay(restored), result)
                self.assertIs(result["verdict"], None if fail_environment else True)

    def test_metadata_must_be_an_object(self):
        for value in (None, True, [], "description"):
            with self.subTest(value=value):
                file = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t")
                with file.open("a", encoding="utf-8") as stream:
                    stream.write("metadata: " + json.dumps(value) + "\n")
                with self.assertRaisesRegex(DocumentError, "/metadata"):
                    build(file, self.registry)

    def test_conditional_local_ref_resolves_before_applying_then_else(self):
        async def probe(args, ctx):
            return args
        # With a JSON object standing in for a string, the else branch
        # incorrectly requires "fallback" before the first handler can run.
        schema = {"$defs": {"input": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "if": {"properties": {"tag": {"type": "string"}}},
            "then": {"required": ["value"]}, "else": {"required": ["fallback"]},
            "properties": {"value": {"type": "integer"}},
        }}, "$ref": "#/$defs/input"}
        self.registry.add("conditional", schema, {}, "return arguments", probe)
        file = self.case("  source: {operation_id: kernel.value, arguments: {value: live}}\n"
                         "  t: {operation_id: conditional, retries: 1.0, arguments: "
                         "{tag: {ref: /current/source/output}, value: 2}}", "[source, t]")
        with Harness(ObservableEnvironment(), self.registry) as session:
            result = session.run(file)
        self.assertIsNone(result["record"]["error"])
        self.assertEqual(result["record"]["runs"]["t"][0]["output"], {"tag": "live", "value": 2})
        # The guard is now fixed. An unrelated dynamic field cannot supply
        # the missing required parameter.
        self.case("  t: {operation_id: conditional, arguments: "
                  "{tag: live, unused: {ref: /current/t/output}}}", "t")
        with self.assertRaisesRegex(DocumentError, "required property"):
            build(self.file, self.registry)

    def test_restart_error_preserves_failed_probe_and_cleanup(self):
        class Environment(ObservableEnvironment):
            async def ensure(self, policy):
                try:
                    raise TimeoutError("new instance not ready")
                finally:
                    raise OSError("could not stop group 123")

        file = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t")
        with Harness(Environment(), self.registry) as session:
            result = session.run(file)
        self.assertIsNone(result["verdict"])
        message = result["record"]["error"]["message"]
        self.assertIn("new instance not ready", message)
        self.assertIn("could not stop group 123", message)

    def test_handle_close_retry_precedes_restart_and_session_can_finish_later(self):
        active = {"ready_to_close": False, "closed": False}
        async def start(args, ctx):
            def close():
                if not active["ready_to_close"]:
                    raise OSError("load active")
                active["closed"] = True
            ctx.handles.register("load", active, close)
            return "load"

        self.registry.add("start", {}, {}, "start load", start)
        environment = ObservableEnvironment()
        session = Harness(environment, self.registry)
        first = session.run(self.case("  t: {operation_id: start}", "t"))
        self.assertEqual(first["record"]["error"]["code"], "handle_close_failed")
        second_case = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t")
        second = session.run(second_case)
        self.assertIsNone(second["verdict"])
        self.assertEqual(second["record"]["error"]["stage"], "environment")
        self.assertEqual(second["record"]["runs"], {})
        self.assertEqual(environment.calls, ["initialize", "restart"])
        with self.assertRaisesRegex(RuntimeError, "clients still active"):
            session.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            session.run(second_case)
        active["ready_to_close"] = True
        session.close()
        self.assertTrue(active["closed"])
        self.assertEqual(environment.calls, ["initialize", "restart", "release"])

    def test_close_waits_for_concurrent_accepted_builds(self):
        file = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t")
        first, second, let_finish, closing = Event(), Event(), Event(), Event()
        def slow_build(*args):
            (second if first.is_set() else first).set()
            if not let_finish.wait(2):
                raise ValueError("test gate timed out")
            return build(*args)

        environment = ObservableEnvironment()
        session = Harness(environment, self.registry)
        def close():
            closing.set()
            session.close()

        with patch("reliability_harness.api.planning.build", side_effect=slow_build):
            with ThreadPoolExecutor(3) as pool:
                run1 = pool.submit(session.run, file)
                self.assertTrue(first.wait(1))
                run2 = pool.submit(session.run, file)
                self.assertTrue(second.wait(1))
                finished = pool.submit(close)
                self.assertTrue(closing.wait(1))
                let_finish.set()
                self.assertTrue(run1.result(timeout=3)["verdict"])
                self.assertTrue(run2.result(timeout=3)["verdict"])
                finished.result(timeout=3)
        self.assertEqual(environment.calls, ["initialize", "restart", "restart", "release"])

    def test_async_generators_finalized_on_close_and_failed_start(self):
        for fail_start in (False, True):
            closed = []
            async def stream():
                try:
                    yield 1
                finally:
                    await asyncio.sleep(0)
                    closed.append(True)

            class Environment(ObservableEnvironment):
                async def initialize(self):
                    self.stream = stream()
                    await self.stream.__anext__()
                    if fail_start:
                        raise OSError("probe failed")

            if fail_start:
                with self.assertRaisesRegex(OSError, "probe failed"):
                    Harness(Environment(), self.registry)
            else:
                Harness(Environment(), self.registry).close()
            self.assertEqual(closed, [True])

    def test_cli_fails_cleanly_and_archives_start_failure(self):
        dest = Path(self.directory.name) / "results"
        template = dest.with_name("engine.yaml")
        template.write_text("adapter: linux\nlaunch: {endpoint: 'http://localhost', argv: [engine]}\n"
                            "ready: {path: /health}\n")
        case = self.case("  t: {operation_id: kernel.value, arguments: {value: 1}}", "t")
        err = StringIO()
        with patch.object(Environment, "initialize", side_effect=OSError("launch failed")), redirect_stderr(err):
            status = cli.main(["run", "--template", str(template), "--case", str(case),
                               "--output-dir", str(dest)])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads((dest / "session.json").read_text())["error"], "launch failed")
        for data, diagnostic in [({}, "required property"), ({"record": {"record_version": 2}},
                                                               "unsupported record_version")]:
            self.file.write_text(json.dumps(data), encoding="utf-8")
            with redirect_stderr(err):
                self.assertEqual(cli.main(["replay", str(self.file)]), 1)
            self.assertIn(diagnostic, err.getvalue())
