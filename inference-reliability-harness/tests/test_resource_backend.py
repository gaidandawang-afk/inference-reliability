from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from reliability_harness import _resource_backend as backend
from reliability_harness import resource_control
from reliability_harness.execution import HandleTable, _AttemptHandles


class ResourceBackendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "cgroup"
        self.group = self.root / "owned"
        self.group.mkdir(parents=True)
        self.proc = Path(self.temp.name) / "proc-cgroup"
        self.proc.write_text("0::/owned\n")
        self.members = [{"pid": 123, "pgid": 123, "start_time": 10, "title": "service"}]
        self.environment = {"CUDA_VISIBLE_DEVICES": "0,1", "NVIDIA_VISIBLE_DEVICES": "all"}

        async def scope(action, **kwargs):
            if action == "members":
                return deepcopy(self.members)
            if action == "process_environment":
                self.assertEqual(kwargs["keys"], ["CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES"])
                return deepcopy(self.environment)
            raise AssertionError(action)

        self.target = SimpleNamespace(pgid=123, container=None, scope=AsyncMock(side_effect=scope))
        self.inspect = {"Id": "container-id", "Image": "image-id", "State": {
            "Pid": 456, "Running": True, "StartedAt": "started"}, "HostConfig": {"NetworkMode": "bridge"}}
        self.command = AsyncMock(side_effect=lambda *args: json.dumps([self.inspect]).encode())
        self.command_patch = patch.object(backend, "_command", self.command)
        self.command_patch.start()
        self.addCleanup(self.command_patch.stop)

        def path(value):
            if str(value).startswith("/proc/") and str(value).endswith("/cgroup"):
                return self.proc
            if str(value) == "/sys/fs/cgroup":
                return self.root
            return Path(value)

        self.path_patch = patch.object(backend, "Path", side_effect=path)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        files = {"cpu.max": "800000 100000", "cpu.stat": "usage_usec 1200000\nnr_throttled 4\nthrottled_usec 500000\n",
                 "cpu.pressure": "some avg10=0 avg60=0 avg300=0 total=125000\n",
                 "memory.high": "max", "memory.current": "16384", "memory.stat": "anon 8192\npgscan 3\npgsteal 2\n",
                 "memory.events.local": "high 5\noom_kill 0\n", "memory.events": "high 99\noom_kill 1\n",
                 "memory.pressure": "some avg10=0 avg60=0 avg300=0 total=250000\n"}
        for name, text in files.items():
            (self.group / name).write_text(text)

    def controller(self, resource, **selector):
        return backend.ResourceController(self.target, {"resource": resource, "exclusive": True, **selector})

    def write_controls(self, controller):
        async def write(values):
            for name, value in values.items():
                (self.group / name).write_text(value)
        controller._write_cgroup = AsyncMock(side_effect=write)

    async def test_cgroup_uses_actual_container_init_scope_and_identity(self):
        self.target.container = "borrowed"
        controller = self.controller("cpu")
        result = await controller.read()
        self.assertEqual(result["scope"]["cgroup"], str(self.group.resolve()))
        self.assertEqual(result["scope"]["container"], "container-id")
        self.assertEqual(result["processes"], self.members)
        self.assertEqual(result["metrics"]["cpu_seconds"], 1.2)
        self.assertEqual(result["metrics"]["throttled_seconds"], .5)
        self.assertEqual(result["metrics"]["cpu_pressure_some_seconds"], .125)
        self.inspect["State"]["StartedAt"] = "restarted"
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            await controller.read()

    async def test_root_cgroup_escape_and_changed_cgroup_are_rejected(self):
        for relative in ["/", "/../../outside"]:
            self.proc.write_text("0::" + relative)
            with self.subTest(relative=relative), self.assertRaises((ValueError, RuntimeError)):
                await self.controller("cpu").read()
        self.proc.write_text("0::/owned")
        controller = self.controller("cpu")
        await controller.read()
        self.proc.write_text("0::/different")
        with self.assertRaisesRegex(RuntimeError, "cgroup identity changed"):
            await controller.read()

    async def test_nonexclusive_unmanaged_and_shared_network_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "exclusive"):
            await backend.ResourceController(self.target, {"resource": "cpu", "exclusive": False}).read()
        self.target.pgid = None
        with self.assertRaisesRegex(ValueError, "exclusive"):
            await self.controller("cpu").read()
        self.target.pgid = 123
        for mode in [None, "host", "container:other"]:
            self.target.container = None if mode is None else "borrowed"
            self.inspect["HostConfig"]["NetworkMode"] = mode
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "private network"):
                await self.controller("network_rate").read()

    async def test_cpu_keeps_original_period_and_restores_unlimited(self):
        (self.group / "cpu.max").write_text("max 200000")
        controller = self.controller("cpu")
        self.write_controls(controller)
        before = await controller.read()
        self.assertIsNone(before["settings"]["value"])
        after = await controller.apply(1.25, before)
        self.assertEqual(after["settings"]["raw"], {"cpu.max": "250000 200000"})
        restored = await controller.restore(before)
        self.assertEqual(restored["settings"], before["settings"])
        with self.assertRaisesRegex(ValueError, "1000"):
            await controller.apply(.0001, before)

    async def test_memory_alignment_local_events_and_exact_restore(self):
        controller = self.controller("memory_high")
        self.write_controls(controller)
        before = await controller.read()
        self.assertEqual(before["metrics"]["memory_high_events"], 5)
        self.assertEqual(before["metrics"]["memory_anon_bytes"], 8192)
        self.assertEqual(before["metrics"]["memory_pressure_some_seconds"], .25)
        with patch.object(backend.os, "sysconf", return_value=4096, create=True):
            after = await controller.apply(12345, before)
            self.assertEqual(after["settings"]["value"], 12288)
            with self.assertRaisesRegex(ValueError, "one page"):
                await controller.apply(4095, before)
        self.assertEqual((await controller.restore(before))["settings"], before["settings"])

    async def test_cgroup_writer_mounts_only_target_and_requires_readback(self):
        self.target.container = "borrowed"
        controller = self.controller("cpu")
        await controller.read()

        async def command(argv, source=None):
            self.assertEqual(argv[:7], ["docker", "run", "--rm", "-i", "--runtime", "runc", "--network"])
            self.assertIn("NVIDIA_VISIBLE_DEVICES=void", argv)
            self.assertIn(f"type=bind,src={self.group.resolve()},dst=/control", argv)
            self.assertEqual(argv[-3], "image-id")
            self.assertEqual(source, backend._CGROUP_WRITE.encode())
            for name, value in json.loads(argv[-1]).items():
                (self.group / name).write_text(value)
            return b"{}"

        with patch.object(backend.os, "access", return_value=False):
            self.command.side_effect = command
            await controller._write_cgroup({"cpu.max": "200000 100000"})
            self.command.side_effect = None
            self.command.return_value = b"{}"
            with self.assertRaisesRegex(RuntimeError, "read back"):
                await controller._write_cgroup({"cpu.max": "300000 100000"})

    async def test_native_restore_after_leader_exit_keeps_original_cgroup(self):
        controller = self.controller("cpu")
        self.write_controls(controller)
        before = await controller.read()
        await controller.apply(2, before)
        self.proc.unlink()
        self.members = []
        writes = controller._write_cgroup.await_count
        with self.assertRaises((ValueError, RuntimeError, FileNotFoundError)):
            await controller.apply(1, before)
        self.assertEqual(controller._write_cgroup.await_count, writes)
        self.assertEqual((self.group / "cpu.max").read_text(), "200000 100000")
        result = await controller.restore(before)
        self.assertEqual(result["settings"], before["settings"])
        self.assertEqual(result["scope"]["cgroup"], str(self.group.resolve()))

    async def test_post_write_observation_failure_restores_original_cpu_settings(self):
        controller = self.controller("cpu")
        self.write_controls(controller)
        original_read = controller.read
        reads = 0

        async def read():
            nonlocal reads
            reads += 1
            if reads == 2:
                raise RuntimeError("post-write observation failed")
            return await original_read()

        controller.read = read
        table = HandleTable()
        ctx = SimpleNamespace(target=self.target, handles=_AttemptHandles(table, None))
        with patch.object(backend, "ResourceController", return_value=controller):
            with self.assertRaisesRegex(RuntimeError, "post-write observation"):
                await resource_control.limit({"resource": "cpu", "exclusive": True, "value": 2}, ctx)
        self.assertEqual((self.group / "cpu.max").read_text(), "800000 100000")
        self.assertEqual(await table.close_all(), [])

    def gpu(self, **selector):
        controller = self.controller("gpu_clock", **selector)
        controller._resolve = AsyncMock()
        state = {"GPU-a": 1200, "GPU-b": 1200}
        aliases = {"0": "GPU-a", "1": "GPU-b", "GPU-a": "GPU-a", "GPU-b": "GPU-b"}
        calls = []

        async def command(*args):
            calls.append(args)
            ident = aliases[args[1]]
            if args[2].startswith("--query-gpu="):
                return f"{ident}, {state[ident]}, 50, 1800, 150.5, 300"
            if args[2].startswith("--query-supported-clocks="):
                return "1800\n1200\n900\n900"
            if args[2] == "-lgc":
                state[ident] = int(args[3].split(",")[0])
            elif args[2] == "-rgc":
                state[ident] = 1800
            else:
                raise AssertionError(args)
            return ""

        controller._gpu_command = AsyncMock(side_effect=command)
        return controller, state, calls

    async def test_gpu_discovery_preserves_unknown_lock_policy(self):
        controller, _, calls = self.gpu()
        result = await controller.read()
        self.assertEqual(result["scope"]["gpu_ids"], ["GPU-a", "GPU-b"])
        self.assertIsNone(result["settings"]["value"])
        self.assertFalse(result["settings"]["raw"]["locked_clock_policy_readable"])
        self.assertIsNone(result["settings"]["declared_restore"])
        self.assertEqual(result["devices"][0]["supported_clock_mhz"], [900, 1200, 1800])
        self.assertFalse(any(call[2] in ("-lgc", "-rgc") for call in calls))

    async def test_gpu_empty_or_unbounded_environment_does_not_discover_other_devices(self):
        for visible in ["", "all", "none", "void", "-1"]:
            self.environment = {"CUDA_VISIBLE_DEVICES": visible, "NVIDIA_VISIBLE_DEVICES": "0,1"}
            controller, _, _ = self.gpu()
            with self.subTest(visible=visible), self.assertRaises(ValueError):
                await controller.read()
            controller._gpu_command.assert_not_awaited()
        self.environment = {"CUDA_VISIBLE_DEVICES": None, "NVIDIA_VISIBLE_DEVICES": "0"}
        controller, _, _ = self.gpu()
        self.assertEqual((await controller.read())["scope"]["gpu_ids"], ["GPU-a"])

    async def test_gpu_duplicate_aliases_and_unsupported_restore_are_rejected(self):
        controller, _, _ = self.gpu(gpu_ids=["0", "GPU-a"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            await controller.read()
        controller, state, calls = self.gpu(gpu_ids=["GPU-a"], restore_clock=777)
        before = await controller.read()
        with self.assertRaises(ValueError):
            await controller.apply(900, before)
        self.assertEqual(state["GPU-a"], 1200)
        self.assertFalse(any(call[2] in ("-lgc", "-rgc") for call in calls))

    async def test_gpu_restores_declared_policy_not_observed_clock(self):
        for policy, restored in [("default", 1800), (900, 900)]:
            controller, state, calls = self.gpu(gpu_ids=["GPU-a"], restore_clock=policy)
            before = await controller.read()
            self.assertEqual(before["devices"][0]["clock_mhz"], 1200)
            after = await controller.apply(900, before)
            self.assertEqual(after["settings"]["value"], 900)
            result = await controller.restore(before)
            self.assertEqual(state["GPU-a"], restored)
            self.assertTrue(result["settings"]["raw"]["restore_command_accepted"])

    async def test_gpu_limit_preflight_rejection_never_mutates_during_cleanup(self):
        for value, policy in [(900, 777), (777, "default")]:
            with self.subTest(value=value, policy=policy):
                controller, state, calls = self.gpu(gpu_ids=["GPU-a"], restore_clock=policy)
                table = HandleTable()
                ctx = SimpleNamespace(target=self.target, handles=_AttemptHandles(table, None))
                with patch.object(backend, "ResourceController", return_value=controller):
                    with self.assertRaises(ValueError):
                        await resource_control.limit({"resource": "gpu_clock", "exclusive": True,
                            "gpu_ids": ["GPU-a"], "restore_clock": policy, "value": value}, ctx)
                self.assertEqual(await table.close_all(), [])
                self.assertEqual(state, {"GPU-a": 1200, "GPU-b": 1200})
                self.assertFalse(any(call[2] in ("-lgc", "-rgc") for call in calls))

    async def test_partial_gpu_apply_failure_restores_every_selected_device(self):
        controller, state, calls = self.gpu(gpu_ids=["GPU-a", "GPU-b"], restore_clock="default")
        original = controller._gpu_command.side_effect

        async def command(*args):
            if args[1:3] == ("GPU-b", "-lgc"):
                raise RuntimeError("second device failed")
            return await original(*args)

        controller._gpu_command.side_effect = command
        table = HandleTable()
        ctx = SimpleNamespace(target=self.target, handles=_AttemptHandles(table, None))
        with patch.object(backend, "ResourceController", return_value=controller):
            with self.assertRaisesRegex(RuntimeError, "second device"):
                await resource_control.limit({"resource": "gpu_clock", "exclusive": True,
                    "gpu_ids": ["GPU-a", "GPU-b"], "restore_clock": "default", "value": 900}, ctx)
        self.assertEqual(state, {"GPU-a": 1800, "GPU-b": 1800})
        self.assertEqual(await table.close_all(), [])

    async def test_network_rate_json_uses_bytes_per_second_and_keeps_stats(self):
        controller = self.controller("network_rate")
        controller._resolve = AsyncMock()
        controller._python = AsyncMock(return_value={"qdiscs": [{"kind": "tbf", "root": True,
            "handle": "1234:", "options": {"rate": 1000000}, "drops": 3, "overlimits": 7,
            "backlog": 1024}], "tx_bytes": 12345, "netns": "net:[7]"})
        result = await controller.read()
        self.assertEqual(result["settings"]["value"], 8000000)
        self.assertEqual(result["metrics"], {"tx_bytes": 12345, "drops": 3, "overlimits": 7,
                                             "backlog_bytes": 1024})
        with self.assertRaisesRegex(ValueError, "noqueue"):
            await controller.apply(8000, result)
        self.assertEqual(controller._python.await_count, 1)


class NetworkProgramTests(unittest.TestCase):
    def run_program(self, action, root):
        calls = []
        self.last_calls = calls
        rows = [deepcopy(root)]

        def command(argv, **kwargs):
            calls.append(argv)
            if argv[1:3] == ["qdisc", "del"]:
                rows[:] = [{"kind": "noqueue", "root": True, "handle": "0:"}]
                return ""
            if argv[1:3] == ["qdisc", "add"]:
                return ""
            return json.dumps(rows)

        path = Mock()
        path.__truediv__ = Mock(return_value=path)
        path.read_text.return_value = "123"
        path.readlink.return_value.as_posix.return_value = "net:[7]"
        args = {"action": action, "interface": "eth0", "handle": "1234:", "value": 8000}
        output = io.StringIO()
        with patch("subprocess.check_output", side_effect=command), patch("pathlib.Path", return_value=path), \
                patch.object(sys, "argv", ["program", json.dumps(args)]), redirect_stdout(output):
            exec(compile(backend._NETWORK, "resource-network", "exec"), {})
        return calls, json.loads(output.getvalue())

    def test_restore_removes_only_owned_tbf(self):
        calls, result = self.run_program("restore", {"kind": "tbf", "handle": "1234:", "root": True})
        deleted = [call for call in calls if call[1:3] == ["qdisc", "del"]]
        self.assertEqual(deleted, [["tc", "qdisc", "del", "dev", "eth0", "root", "handle", "1234:"]])
        self.assertEqual(result["qdiscs"][0]["kind"], "noqueue")

    def test_foreign_qdisc_is_preserved(self):
        for root in [{"kind": "tbf", "handle": "5678:", "root": True},
                     {"kind": "fq_codel", "handle": "1234:", "root": True}]:
            with self.subTest(root=root), self.assertRaisesRegex(RuntimeError, "changed outside"):
                self.run_program("restore", root)
            self.assertFalse(any(call[1:3] == ["qdisc", "del"] for call in self.last_calls))

    def test_noqueue_restore_is_idempotent_and_apply_is_add_in_bits(self):
        root = {"kind": "noqueue", "handle": "0:", "root": True}
        calls, _ = self.run_program("restore", root)
        self.assertFalse(any(call[1:3] == ["qdisc", "del"] for call in calls))
        calls, _ = self.run_program("apply", root)
        self.assertEqual(calls[0][1:3], ["qdisc", "add"])
        self.assertIn("8000bit", calls[0])


if __name__ == "__main__":
    unittest.main()
