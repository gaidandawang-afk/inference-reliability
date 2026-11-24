import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from reliability_harness.api import default_registry
from reliability_harness.execution import HandleTable, _AttemptHandles
from reliability_harness.load import sample_text


class Response:
    status_code = 200
    headers = {"content-type": "text/event-stream"}

    def __init__(self, engine, body, delay=.01, short=False):
        self.engine, self.body, self.delay, self.short = engine, body, delay, short

    async def aiter_lines(self):
        body = self.body
        rid = body.get("rid", "cmpl-" + body["prompt"].split(":")[0]) if self.engine == "vllm" else body["rid"]
        budget = body["sampling_params"]["max_new_tokens"] if self.engine == "sglang" else body["max_tokens"]
        for tokens in [1, budget - int(self.short)]:
            await asyncio.sleep(self.delay)
            reason = "length" if tokens > 1 else None
            if self.engine == "sglang":
                event = {"text": "word", "meta_info": {"id": rid, "prompt_tokens": 20,
                    "completion_tokens": tokens, "finish_reason": {"type": reason} if reason else None}}
            else:
                event = {"id": rid, "usage": {"prompt_tokens": 20, "completion_tokens": tokens},
                         "choices": [{"index": 0, "text": "word", "finish_reason": reason}]}
            yield "data: " + json.dumps(event)
            yield ""
        yield "data: [DONE]"
        yield ""

    async def aread(self):
        return b"rejected"


class LoadOperations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = HandleTable()
        self.ctx = SimpleNamespace(target=object(), handles=_AttemptHandles(self.table, None))

    async def asyncTearDown(self):
        self.assertEqual(await self.table.close_all(), [])

    def transport(self, engine, *, delay=.01, short=False, reject=False):
        @asynccontextmanager
        async def response(target, method, path, body, **kwargs):
            result = Response(engine, body, delay, short)
            if reject:
                result.status_code = 400
            yield result
        return patch("reliability_harness.net.open_response", response)

    async def call(self, registry, name, arguments):
        op = registry.resolve("inference.load." + name)
        Draft202012Validator(op.input_schema).validate(arguments)
        result = await op.handler(arguments, self.ctx)
        Draft202012Validator(op.output_schema).validate(result)
        return result

    async def test_both_protocols_keep_complete_per_request_results(self):
        for engine in ["sglang", "vllm"]:
            registry = default_registry(operation_adapter=engine)
            async def models(*args):
                return {"status_code": 200, "body": {"data": [{"id": "model"}]}}
            with self.transport(engine), patch("reliability_harness.net.http_request", models):
                started = await self.call(registry, "start", {"source": "small_text", "pattern": "burst",
                    "request_count": 16, "concurrency": 16, "max_new_tokens": 8})
                key = {"handle_id": started["handle_id"]}
                # The starting task's lease is deliberately invalid after return.
                self.ctx.handles.active = False
                self.ctx = SimpleNamespace(target=self.ctx.target, handles=_AttemptHandles(self.table, None))
                result = await self.call(registry, "collect", key)
            self.assertEqual(result["sent_count"], 16)
            self.assertEqual(len({r["rid"] for r in result["requests"]}), 16)
            for row in result["requests"]:
                self.assertEqual(row["completion_tokens"], 8)
                self.assertEqual(row["prompt_tokens"], 20)
                self.assertTrue(row["done"] and row["ended"] and row["rid_consistent"])
                self.assertIsNone(row["error"])
                self.assertLessEqual(row["sent_at"], row["first_output_at"])
                self.assertLessEqual(row["first_output_at"], row["end_at"])

    async def test_background_consumes_before_collect_and_stop_preserves_active_request(self):
        registry = default_registry()
        with self.transport("sglang", delay=.08):
            started = await self.call(registry, "start", {"source": "mixed_text", "pattern": "constant_rate",
                "duration_seconds": 2, "requests_per_second": 2, "concurrency": 4, "max_new_tokens": 8})
            key = {"handle_id": started["handle_id"]}
            await asyncio.sleep(.11)
            load = self.ctx.handles.get(started["handle_id"])
            self.assertIsNotNone(load.requests[0]["first_output_at"])
            status = await self.call(registry, "status", key)
            self.assertEqual(status["inflight"], 1)
            await self.call(registry, "stop", key)
            result = await self.call(registry, "collect", key)
        self.assertEqual(result["planned_count"], 4)
        self.assertEqual(result["sent_count"], 1)
        self.assertTrue(result["requests"][0]["done"])
        self.assertEqual([r["not_sent_reason"] for r in result["requests"]], [None, "stopped", "stopped", "stopped"])

    async def test_saturation_is_recorded_without_changing_arrival_schedule(self):
        registry = default_registry()
        with self.transport("sglang", delay=.1):
            started = await self.call(registry, "start", {"source": "small_text", "pattern": "constant_rate",
                "duration_seconds": .1, "requests_per_second": 50, "concurrency": 1, "max_new_tokens": 8})
            result = await self.call(registry, "collect", {"handle_id": started["handle_id"]})
        self.assertEqual(result["planned_count"], 5)
        self.assertEqual(result["sent_count"], 1)
        self.assertEqual([r["not_sent_reason"] for r in result["requests"]][1:], ["concurrency_limit"] * 4)
        for i, row in enumerate(result["requests"]):
            self.assertAlmostEqual(row["scheduled_at"] - started["started_at"], i / 50)

    async def test_stop_prevents_a_scheduled_task_from_beginning_a_request(self):
        registry = default_registry()
        with patch("reliability_harness.load.receive") as receive:
            started = await self.call(registry, "start", {"source": "small_text", "pattern": "burst",
                "request_count": 1, "concurrency": 1, "max_new_tokens": 8})
            key = {"handle_id": started["handle_id"]}
            await asyncio.sleep(0)
            load = self.ctx.handles.get(started["handle_id"])
            self.assertEqual(len(load.active), 1)
            self.assertIsNone(load.requests[0]["sent_at"])
            await self.call(registry, "stop", key)
            result = await self.call(registry, "collect", key)
            receive.assert_not_awaited()
        self.assertEqual(result["sent_count"], 0)
        row, = result["requests"]
        self.assertEqual(row["not_sent_reason"], "stopped")
        self.assertIsNone(row["sent_at"])
        self.assertIsNone(row["end_at"])

    async def test_burst_respects_inflight_limit_and_keeps_unsent_entries(self):
        registry = default_registry()
        with self.transport("sglang", delay=.05):
            started = await self.call(registry, "start", {"source": "long_text", "pattern": "burst",
                "request_count": 8, "concurrency": 4, "max_new_tokens": 8})
            result = await self.call(registry, "collect", {"handle_id": started["handle_id"]})
        self.assertEqual(result["planned_count"], 8)
        self.assertEqual(result["sent_count"], 4)
        self.assertTrue(all(r["done"] for r in result["requests"][:4]))
        self.assertTrue(all(r["scheduled_at"] == started["started_at"] for r in result["requests"]))
        self.assertEqual([r["not_sent_reason"] for r in result["requests"]][4:], ["concurrency_limit"] * 4)

    async def test_short_delivery_http_error_and_timeout_remain_observations(self):
        registry = default_registry()
        settings = [(dict(short=True), 1), (dict(reject=True), 1), (dict(delay=.1), .02)]
        for transport, timeout in settings:
            with self.transport("sglang", **transport):
                started = await self.call(registry, "start", {"source": "small_text", "pattern": "burst",
                    "request_count": 1, "concurrency": 1, "max_new_tokens": 8, "request_timeout_seconds": timeout})
                result = await self.call(registry, "collect", {"handle_id": started["handle_id"]})
            row, = result["requests"]
            if transport.get("short"):
                self.assertEqual(row["status_code"], 200)
                self.assertEqual(row["finish_type"], "length")
                self.assertEqual(row["completion_tokens"], 7)
                self.assertTrue(row["done"])
            elif transport.get("reject"):
                self.assertEqual(row["status_code"], 400)
                self.assertEqual(row["error"]["type"], "response")
            else:
                self.assertEqual(row["error"]["type"], "TimeoutError")
                self.assertFalse(row["done"])

    async def test_cleanup_joins_background_tasks(self):
        registry = default_registry()
        with self.transport("sglang", delay=10):
            started = await self.call(registry, "start", {"source": "small_text", "pattern": "constant_rate",
                "duration_seconds": 10, "requests_per_second": 4, "concurrency": 4, "max_new_tokens": 8})
            await asyncio.sleep(.02)
            load = self.ctx.handles.get(started["handle_id"])
            self.assertEqual(await self.table.close_all(), [])
            self.assertTrue(load.task.done())
            self.assertTrue(all(task.done() for task in load.active))

    def test_text_sources_are_deterministic_and_distinct(self):
        self.assertEqual(sample_text("long_text", 2), sample_text("long_text", 2))
        self.assertNotEqual(sample_text("long_text", 2), sample_text("long_text", 3))
        self.assertEqual(sample_text("long_text", 2).count(" section2"), 1200)


if __name__ == "__main__":
    unittest.main()
