import asyncio
from copy import deepcopy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from jsonschema import Draft202012Validator, ValidationError

from reliability_harness.api import default_registry
from reliability_harness.execution import HandleTable, _AttemptHandles, execute


class Controller:
    def __init__(self):
        self.resource = "cpu"
        self.settings = {"value": 8, "raw": "800000 100000"}
        self.trace = []
        self.apply_started = asyncio.Event()
        self.apply_gate = asyncio.Event()
        self.apply_gate.set()
        self.restore_started = asyncio.Event()
        self.restore_gate = asyncio.Event()
        self.restore_gate.set()
        self.apply_error = None
        self.restore_errors = 0
        self.read_errors = 0

    async def read(self):
        if self.read_errors:
            self.read_errors -= 1
            raise RuntimeError("read failed")
        return {"resource": self.resource, "scope": {"cgroup": "owned"},
                "settings": deepcopy(self.settings), "metrics": {}, "devices": [], "processes": [],
                "monotonic_seconds": asyncio.get_running_loop().time()}

    async def apply(self, value, before):
        self.trace.append("apply_started")
        self.apply_started.set()
        await self.apply_gate.wait()
        self.settings = {"value": value, "raw": "changed"}
        self.trace.append("apply_committed")
        if self.apply_error:
            raise self.apply_error
        return await self.read()

    async def restore(self, before):
        self.trace.append("restore_started")
        self.restore_started.set()
        await self.restore_gate.wait()
        if self.restore_errors:
            self.restore_errors -= 1
            raise RuntimeError("restore failed")
        self.settings = deepcopy(before["settings"])
        self.trace.append("restore_committed")
        return await self.read()


class ResourceOperations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.table = HandleTable()
        self.ctx = SimpleNamespace(target=object(), handles=_AttemptHandles(self.table, None))
        self.controller = Controller()
        self.factory = Mock(return_value=self.controller)
        self.backend = patch.dict(sys.modules, {"reliability_harness._resource_backend":
                                               SimpleNamespace(ResourceController=self.factory)})
        self.backend.start()
        self.addCleanup(self.backend.stop)
        self.registry = default_registry(operation_adapter="http")
        self.args = {"resource": "cpu", "exclusive": True, "value": 2}

    async def asyncTearDown(self):
        self.controller.apply_gate.set()
        self.controller.restore_gate.set()
        self.assertEqual(await self.table.close_all(), [])

    async def call(self, name, args):
        operation = self.registry.resolve("harness.resource." + name)
        Draft202012Validator(operation.input_schema).validate(args)
        result = await operation.handler(deepcopy(args), self.ctx)
        Draft202012Validator(operation.output_schema).validate(result)
        return result

    async def test_read_limit_restore_preserves_original_settings_and_removes_handle(self):
        before = await self.call("read", {"resource": "cpu", "exclusive": True})
        self.assertFalse(self.table._entries)
        result = await self.call("limit", self.args)
        self.assertEqual(result["before"]["settings"], before["settings"])
        self.assertEqual(result["after"]["settings"]["value"], 2)
        self.assertEqual(result["requested"], self.args)
        lease = self.ctx.handles.get(result["handle_id"])
        result["before"]["settings"]["raw"] = "caller mutation"
        # A later operation gets a fresh attempt-scoped handle facade.
        self.ctx.handles.active = False
        self.ctx.handles = _AttemptHandles(self.table, None)
        restored = await self.call("restore", {"handle_id": result["handle_id"]})
        self.assertEqual(restored["before"]["settings"]["value"], 2)
        self.assertEqual(restored["after"]["settings"], before["settings"])
        self.assertFalse(self.table._entries)
        self.assertEqual(await lease.close(), restored)
        self.assertEqual(self.controller.trace.count("restore_committed"), 1)

    async def test_partial_apply_failure_restores_before_propagating(self):
        self.controller.apply_error = RuntimeError("partial apply failed")
        with self.assertRaisesRegex(RuntimeError, "partial apply failed"):
            await self.call("limit", self.args)
        self.assertEqual(self.controller.settings, {"value": 8, "raw": "800000 100000"})
        self.assertEqual(self.controller.trace, ["apply_started", "apply_committed",
                                                "restore_started", "restore_committed"])
        self.assertEqual(await self.table.close_all(), [])
        self.assertEqual(self.controller.trace.count("restore_committed"), 1)

    async def test_cancel_waits_for_commit_before_concurrent_cleanup(self):
        self.controller.apply_gate.clear()
        task = asyncio.create_task(self.call("limit", self.args))
        await self.controller.apply_started.wait()
        self.assertEqual(len(self.table._entries), 1)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()  # Repeated cancellation must not release the mutation lock.
        cleanup = asyncio.create_task(self.table.close_all())
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertNotIn("restore_started", self.controller.trace)
        self.controller.apply_gate.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await cleanup, [])
        self.assertEqual(self.controller.settings["value"], 8)
        self.assertEqual(self.controller.trace, ["apply_started", "apply_committed",
                                                "restore_started", "restore_committed"])

    async def test_cancelled_restore_finishes_once_and_cleanup_removes_handle(self):
        result = await self.call("limit", self.args)
        self.controller.restore_gate.clear()
        task = asyncio.create_task(self.call("restore", {"handle_id": result["handle_id"]}))
        await self.controller.restore_started.wait()
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.controller.restore_gate.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIn(result["handle_id"], self.table._entries)
        self.assertEqual(await self.table.close_all(), [])
        self.assertEqual(self.controller.trace.count("restore_committed"), 1)

    async def test_restore_failure_retains_handle_for_session_retry(self):
        result = await self.call("limit", self.args)
        self.controller.restore_errors = 1
        with self.assertRaisesRegex(RuntimeError, "restore failed"):
            await self.call("restore", {"handle_id": result["handle_id"]})
        self.assertIn(result["handle_id"], self.table._entries)
        self.assertEqual(self.controller.settings["value"], 2)
        self.assertEqual(await self.table.close_all(), [])
        self.assertEqual(self.controller.settings["value"], 8)

    async def test_failed_current_read_still_attempts_restore(self):
        result = await self.call("limit", self.args)
        self.controller.read_errors = 1
        with self.assertRaisesRegex(RuntimeError, "read failed"):
            await self.call("restore", {"handle_id": result["handle_id"]})
        self.assertEqual(self.controller.settings["value"], 8)
        self.assertIn(result["handle_id"], self.table._entries)

    async def test_executor_timeout_restores_after_pending_apply(self):
        self.controller.apply_gate.clear()
        operation = self.registry.resolve("harness.resource.limit")
        plan = {"id": "timeout", "tasks": {"limit": {"operation_id": operation.operation_id,
                "arguments": self.args, "timeout": .01}}, "flow": "limit", "criteria": {"ok": True}}

        async def complete_mutation():
            await self.controller.apply_started.wait()
            await asyncio.sleep(.03)
            self.controller.apply_gate.set()

        completion = asyncio.create_task(complete_mutation())
        record = await execute(plan, {operation.operation_id: operation}, self.ctx.target, handles=self.table)
        await completion
        self.assertEqual(record["error"]["code"], "timeout")
        self.assertEqual(self.controller.settings["value"], 8)
        self.assertEqual(self.controller.trace.count("restore_committed"), 1)

    async def test_selectors_and_gpu_restoration_declaration(self):
        self.controller.resource = "network_rate"
        await self.call("read", {"resource": "network_rate", "exclusive": True})
        self.assertEqual(self.factory.call_args.args[1]["interface"], "eth0")
        self.controller.resource = "gpu_clock"
        await self.call("read", {"resource": "gpu_clock", "exclusive": True, "gpu_ids": ["GPU-a"]})
        await self.call("read", {"resource": "gpu_clock", "exclusive": True})
        self.assertNotIn("gpu_ids", self.factory.call_args.args[1])
        await self.call("read", {"resource": "gpu_clock", "exclusive": True, "gpu_ids": []})
        self.assertEqual(self.factory.call_args.args[1]["gpu_ids"], [])
        result = await self.call("limit", {"resource": "gpu_clock", "exclusive": True, "gpu_ids": ["GPU-a"],
                                          "restore_clock": "default", "value": 900})
        self.assertEqual(result["requested"]["restore_clock"], "default")

    async def test_invalid_selectors_are_rejected_before_backend_access(self):
        gpu = {"resource": "gpu_clock", "exclusive": True, "gpu_ids": ["GPU-a"],
               "restore_clock": "default", "value": 900}
        invalid = [{**self.args, "exclusive": False}, {**self.args, "value": 0},
                   {**self.args, "gpu_ids": ["GPU-a"]}, {**self.args, "interface": "eth0"},
                   {**self.args, "unexpected": 1}, {**gpu, "gpu_ids": []},
                   {**gpu, "gpu_ids": ["GPU-a", "GPU-a"]}, {**gpu, "restore_clock": 0},
                   {key: value for key, value in gpu.items() if key != "gpu_ids"},
                   {key: value for key, value in gpu.items() if key != "restore_clock"}]
        for args in invalid:
            with self.subTest(args=args), self.assertRaises(ValidationError):
                await self.call("limit", args)
        self.factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
