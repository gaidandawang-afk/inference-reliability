import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from reliability_harness import _linux_scope as scope
from reliability_harness.observability import resources_sample


class ResourceClock(unittest.IsolatedAsyncioTestCase):
    async def test_public_timestamps_use_harness_clock(self):
        target = SimpleNamespace(scope=AsyncMock(return_value={"started_at": 2.1, "monotonic_seconds": 2.9,
                                                              "metric_times": {"io_read_bytes": 2.2}}))
        with patch("reliability_harness.observability.time.monotonic", side_effect=[2, 3]):
            result = await resources_sample({}, SimpleNamespace(target=target))
        self.assertEqual(result["started_at"], 2)
        self.assertEqual(result["monotonic_seconds"], 3)
        self.assertEqual(result["metric_times"]["io_read_bytes"], 2.2)


class ResourceSnapshots(unittest.TestCase):
    def process_sample(self, changed, slow_maps=False):
        member = {"pid": 99, "pgid": 99, "start_time": 7, "title": "ray::IDLE"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "status").write_text("VmRSS: 4 kB\nRssShmem: 1 kB\nVmPTE: 2 kB\nThreads: 1\n")
            (root / "stat").write_text("99 (ray) " + " ".join(["0"] * 20))
            (root / "io").write_text("read_bytes: 12\nwrite_bytes: 34\n")
            (root / "maps").write_text("one mapping\n")
            (root / "fd").mkdir()
            now = [5.0]
            original_read_text = Path.read_text
            def read_text(path, *args, **kwargs):
                if slow_maps and path.name == "maps":
                    now[0] += 7
                return original_read_text(path, *args, **kwargs)
            with patch.object(scope, "Path", return_value=root), \
                 patch.object(Path, "read_text", read_text), \
                 patch.object(scope.time, "monotonic", side_effect=lambda: now[0]), \
                 patch.object(scope.os, "sysconf", return_value=100, create=True), \
                 patch.object(scope, "group_member", return_value={**member, **changed}):
                return scope._process_resources(member, 99)

    def test_changed_process_title_preserves_identity_and_sample(self):
        row, _, _ = self.process_sample({"title": "ray::RayWorkerWrapper"})
        self.assertEqual((row["pid"], row["pgid"], row["start_time"]), (99, 99, 7))
        self.assertEqual(row["rss_bytes"], 4096)

    def test_changed_process_start_time_rejects_reused_pid(self):
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            self.process_sample({"start_time": 8})

    def test_slow_mapping_read_does_not_move_process_cpu_timestamp(self):
        row, _, _ = self.process_sample({}, slow_maps=True)
        self.assertEqual(row["cpu_sampled_at"], 5.0)
        self.assertEqual(row["cpu_tick_seconds"], 0.01)

    def sample(self, process_error=False, cgroup=False):
        row = {"pid": 99, "pgid": 99, "start_time": 7, "title": "server",
               "rss_bytes": 4096, "fds": 4, "threads": 2, "shared_memory_bytes": 1024,
               "kernel_memory_bytes": 2048, "cpu_seconds": 1.5, "cpu_sampled_at": 2.0, "mapping_count": 3,
               "io_read_bytes": 12, "io_write_bytes": 34}
        member = {k: row[k] for k in ("pid", "pgid", "start_time", "title")}
        with patch.object(scope, "_process_resources", side_effect=OSError("gone") if process_error else None,
                          return_value=(row, {"42"}, {})), \
             patch.object(scope, "_cgroup_resources", side_effect=None if cgroup else ValueError("shared cgroup"),
                          return_value=({"host_memory_bytes": 8000, "shared_memory_bytes": 2000,
                                         "kernel_memory_bytes": 4000, "cpu_seconds": 25}, {},
                                        "exclusive cgroup v2 /service", {"cpu_seconds": 3.0}, [])), \
             patch.object(scope, "_socket_queues", return_value=[
                 {"protocol": "tcp", "state": "0A", "inode": "1", "tx": 0, "rx": 500, "units": "connections"},
                 {"protocol": "tcp", "state": "01", "inode": "2", "tx": 24, "rx": 40, "units": "data_bytes"},
                 {"protocol": "udp", "state": "07", "inode": "3", "tx": 80, "rx": 160, "units": "memory_bytes"}]), \
             patch.object(scope, "_exclusive_netns", side_effect=ValueError("shared namespace")), \
             patch.object(scope, "_device_resources", side_effect=FileNotFoundError("driver unavailable")), \
             patch.object(scope, "_device_links", side_effect=ValueError("driver counters unavailable")):
            return scope.sample_resource_details([member], 99)

    def test_partial_capabilities_preserve_values_and_missing_fields(self):
        result = self.sample()
        self.assertEqual(result["metrics"]["cpu_seconds"], 1.5)
        self.assertEqual(result["metrics"]["process_cpu_seconds"], 1.5)
        self.assertEqual(result["metrics"]["io_write_bytes"], 34)
        self.assertIsNone(result["metrics"]["host_memory_bytes"])
        self.assertEqual(result["metrics"]["socket_bytes"], 64)
        self.assertEqual(result["metrics"]["tcp_queue_bytes"], 64)
        self.assertEqual(result["metrics"]["udp_memory_bytes"], 240)
        self.assertEqual(result["processes"][0]["rss_bytes"], 4096)
        for field in ("host_memory_bytes", "kernel_memory_bytes", "shared_memory_bytes", "disk_bytes",
                      "network_tx_bytes", "conntrack_count", "device_memory_bytes", "device_tx_bytes"):
            self.assertIsNone(result["metrics"][field])
            self.assertTrue(result["errors"][field])
        self.assertGreaterEqual(result["monotonic_seconds"], result["started_at"])

    def test_incomplete_process_sample_does_not_publish_partial_sum(self):
        result = self.sample(process_error=True)
        self.assertEqual(result["processes"], [])
        for key in ("host_memory_bytes", "cpu_seconds", "process_cpu_seconds", "fd_count", "task_count", "mapping_count"):
            self.assertIsNone(result["metrics"][key])
        self.assertIn("process:99", result["errors"])

    def test_exclusive_cgroup_uses_its_own_accounting(self):
        result = self.sample(cgroup=True)
        self.assertEqual(result["metrics"]["host_memory_bytes"], 8000)
        self.assertEqual(result["metrics"]["shared_memory_bytes"], 2000)
        self.assertEqual(result["metrics"]["kernel_memory_bytes"], 4000)
        self.assertEqual(result["sources"]["host_memory_bytes"], "exclusive cgroup v2 /service")
        self.assertEqual(result["metrics"]["cpu_seconds"], 25)
        self.assertEqual(result["metric_times"]["cpu_seconds"], 3.0)
        self.assertEqual(result["metrics"]["process_cpu_seconds"], 1.5)
        self.assertEqual(result["metric_times"]["process_cpu_seconds"], 2.0)
        self.assertIn("owned process group", result["sources"]["process_cpu_seconds"])

    def test_driver_missing_pid_mapping_does_not_become_zero(self):
        with patch.object(scope.subprocess, "check_output", return_value="100, GPU-other, 10\n"):
            with self.assertRaisesRegex(ValueError, "cannot be attributed"):
                scope._device_resources([{"pid": 99}], [])

    def test_declared_devices_require_complete_driver_results(self):
        with patch.object(scope.subprocess, "check_output", return_value="GPU-0, 10\n"):
            with self.assertRaisesRegex(ValueError, "every declared device"):
                scope._device_resources([{"pid": 99}], ["0", "1"])

    def test_per_device_memory_and_capacity_are_preserved(self):
        with patch.object(scope.subprocess, "check_output", return_value="GPU-a, 10, 100\nGPU-b, 90, 100\n"), \
             patch.object(scope.time, "monotonic", return_value=3.5):
            devices = scope._device_resources([{"pid": 99}], ["0", "1"])
        self.assertEqual(devices, [
            {"id": "GPU-a", "used_bytes": 10 * 1024**2, "total_bytes": 100 * 1024**2, "monotonic_seconds": 3.5},
            {"id": "GPU-b", "used_bytes": 90 * 1024**2, "total_bytes": 100 * 1024**2, "monotonic_seconds": 3.5}])
        with patch.object(scope.subprocess, "check_output", side_effect=[
                "99, GPU-a, 10\n100, GPU-b, 999\n", "GPU-a, 100\n"]):
            attributed = scope._device_resources([{"pid": 99}], [])
        self.assertEqual([(row["id"], row["used_bytes"], row["total_bytes"]) for row in attributed],
                         [("GPU-a", 10 * 1024**2, 100 * 1024**2)])

    def test_cpu_capacity_uses_affinity_cpuset_and_ancestor_quota(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root / "service"
            child.mkdir()
            (root / "cpu.max").write_text("150000 100000")
            (child / "cpu.max").write_text("300000 100000")
            (child / "cpuset.cpus.effective").write_text("2-5")
            with patch.object(scope.os, "sched_getaffinity", return_value={1, 2, 3}, create=True):
                self.assertEqual(scope._cpu_capacity([{"pid": 99}], child, root), 1.5)
                (root / "cpu.max").write_text("max 100000")
                self.assertEqual(scope._cpu_capacity([{"pid": 99}], child, root), 2)
                (child / "cpu.max").unlink()
                (root / "cgroup.subtree_control").write_text("cpu")
                with self.assertRaisesRegex(ValueError, "no readable cpu.max"):
                    scope._cpu_capacity([{"pid": 99}], child, root)
            with patch.object(scope.os, "sched_getaffinity", side_effect=PermissionError("denied"), create=True):
                with self.assertRaises(PermissionError):
                    scope._cpu_capacity([{"pid": 99}], child, root)

    def test_socket_rows_distinguish_listen_counts_tcp_data_and_udp_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tcp").write_text(
                "header\n0: addr addr 0A 00000000:00000005 0 0 0 0 42\n"
                "1: addr addr 01 00000018:00000028 0 0 0 0 43\n"
                "2: addr addr 01 000FFFFF:000FFFFF 0 0 0 0 999\n")
            (root / "udp").write_text("header\n0: addr addr 07 00000050:000000A0 0 0 0 0 44\n")
            with patch.object(scope, "Path", return_value=root):
                rows = scope._socket_queues({"42", "43", "44"})
        self.assertEqual([(row["protocol"], row["state"], row["inode"], row["tx"], row["rx"], row["units"])
                          for row in rows], [("tcp", "0A", "42", 0, 5, "connections"),
                                            ("tcp", "01", "43", 24, 40, "data_bytes"),
                                            ("udp", "07", "44", 80, 160, "memory_bytes")])

    def test_network_interfaces_use_loopback_flag_and_keep_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            net = root / "dev"
            net.write_text("header\nheader\nlo: 100 0 0 0 0 0 0 0 100 0 0 0 0 0 0 0\n"
                           "eth0: 200 0 0 0 0 0 0 0 300 0 0 0 0 0 0 0\n")
            for name, flags in (("lo", "0x9"), ("eth0", "0x1003")):
                (root / name).mkdir()
                (root / name / "flags").write_text(flags)
            with patch.object(scope, "Path", side_effect=lambda name: net if name == "/proc/net/dev" else root), \
                 patch.object(scope.time, "monotonic", return_value=10):
                rows = scope._network_interfaces()
        self.assertEqual(rows, [
            {"name": "lo", "is_loopback": True, "rx_bytes": 100, "tx_bytes": 100, "monotonic_seconds": 10},
            {"name": "eth0", "is_loopback": False, "rx_bytes": 200, "tx_bytes": 300, "monotonic_seconds": 10}])

    def test_late_gpu_query_does_not_move_io_measurement_time(self):
        now = [10.0]
        row = {"pid": 99, "pgid": 99, "start_time": 1, "title": "server", "cpu_seconds": 1, "cpu_sampled_at": 9,
               "fds": 1, "threads": 1, "io_read_bytes": 2, "io_write_bytes": 3, "mapping_count": 1}
        def slow_links(_):
            now[0] += 5
            return 100, 200
        with patch.object(scope.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(scope, "_process_resources", return_value=(row, set(), {})), \
             patch.object(scope, "_cgroup_resources", return_value=(
                 {"io_read_bytes": 20, "io_write_bytes": 30}, {}, "cgroup", 
                 {"io_read_bytes": 10, "io_write_bytes": 10}, [])), \
             patch.object(scope, "_socket_queues", return_value=[]), \
             patch.object(scope, "_exclusive_netns", side_effect=ValueError("not owned")), \
             patch.object(scope, "_storage_usage", return_value=(0, 0)), \
             patch.object(scope, "_device_resources", return_value=[
                 {"id": "GPU-a", "used_bytes": 10, "total_bytes": 100, "monotonic_seconds": 10}]), \
             patch.object(scope, "_device_links", side_effect=slow_links):
            result = scope.sample_resource_details([row], 99, gpu_ids=["0"])
        self.assertEqual(result["metric_times"]["io_read_bytes"], 10)
        self.assertEqual(result["metric_times"]["process_cpu_seconds"], 9)
        self.assertEqual(result["metric_times"]["device_tx_bytes"], 15)
        self.assertEqual(result["monotonic_seconds"], 15)

    def test_device_links_require_all_tx_rx_pairs_and_convert_kib_to_bytes(self):
        output = ("GPU 4: NVIDIA H20 (UUID: GPU-test)\n"
                  "\t Link 0: Data Tx: 123 KiB\n\t Link 0: Data Rx: 456 KiB\n"
                  "\t Link 1: Data Tx: 789 KiB\n\t Link 1: Data Rx: 1011 KiB\n")
        with patch.object(scope.subprocess, "check_output", return_value=output):
            self.assertEqual(scope._device_links(["4"]), (912 * 1024, 1467 * 1024))
        for output in ("Not Supported\n", "Link 0: Data Tx: 12 KiB\n", "Link 0: Data Rx: N/A\n"):
            with self.subTest(output=output), patch.object(scope.subprocess, "check_output", return_value=output):
                with self.assertRaises(ValueError):
                    scope._device_links(["4"])

    def test_cgroup_memory_cpu_and_io_have_distinct_accounting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "memory.current").write_text("8000\n")
            (root / "memory.stat").write_text("anon 1000\nshmem 2000\npagetables 3000\nslab_unreclaimable 1000\n")
            (root / "cpu.stat").write_text("usage_usec 2500000\n")
            (root / "io.stat").write_text("8:0 rbytes=100 wbytes=200 rios=1 wios=2\n")
            with patch.object(scope, "_cgroup_folder", return_value=root), \
                 patch.object(scope, "_cpu_capacity", return_value=2):
                values, errors, source, times, devices = scope._cgroup_resources([{"pid": 99}], True)
                self.assertEqual(values["host_memory_bytes"], 8000)
                self.assertEqual(values["anonymous_memory_bytes"], 1000)
                self.assertEqual(values["kernel_memory_bytes"], 4000)
                self.assertEqual(values["cpu_seconds"], 2.5)
                self.assertEqual(values["io_read_bytes"], 100)
                self.assertEqual(values["io_write_bytes"], 200)
                self.assertEqual(values["io_read_operations"], 1)
                self.assertEqual(values["io_write_operations"], 2)
                self.assertEqual(devices[0]["raw"], "8:0 rbytes=100 wbytes=200 rios=1 wios=2")
                self.assertEqual(times["io_write_bytes"], devices[0]["monotonic_seconds"])
                self.assertEqual(values["cpu_capacity_cores"], 2)
                self.assertEqual(errors, {})
                self.assertIn("includes container helpers", source)
                (root / "memory.stat").unlink()
                values, errors, _, _, _ = scope._cgroup_resources([{"pid": 99}], True)
                self.assertEqual(values["host_memory_bytes"], 8000)
                self.assertNotIn("kernel_memory_bytes", values)
                self.assertIn("kernel_memory_bytes", errors)


@unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
class LinuxResources(unittest.TestCase):
    def test_scoped_live_child_and_storage_hardlink_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "data"
            file.write_bytes(b"x" * 8192)
            os.link(file, root / "alias")
            info = file.stat()
            blocks, inodes = scope._storage_usage([directory], {
                (info.st_dev, info.st_ino): (info.st_blocks * 512, str(file)),
                (99, 99): (100000, "/unrelated/deleted")})
            self.assertEqual(inodes, 2)
            self.assertEqual(blocks, root.stat().st_blocks * 512 + info.st_blocks * 512)
            token = "resources-unit-test"
            child = subprocess.Popen([sys.executable, "-c", "import time;print('ready',flush=True);time.sleep(60)"],
                                     start_new_session=True, stdout=subprocess.PIPE, text=True,
                                     env={**os.environ, "RELIABILITY_HARNESS_GROUP": token})
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                with patch.object(scope, "_device_resources", side_effect=ValueError("not selected")), \
                     patch.object(scope, "_device_links", side_effect=ValueError("not selected")):
                    result = scope.execute("resource_details", {"pgid": child.pid, "token": token, "paths": [directory]})
                self.assertEqual([p["pid"] for p in result["processes"]], [child.pid])
                self.assertGreater(result["processes"][0]["rss_bytes"], 0)
                process = result["processes"][0]
                self.assertEqual(result["metrics"]["process_cpu_seconds"], process["cpu_seconds"])
                self.assertEqual(process["cpu_tick_seconds"], 1 / os.sysconf("SC_CLK_TCK"))
                self.assertLessEqual(result["started_at"], process["cpu_sampled_at"])
                self.assertLessEqual(process["cpu_sampled_at"], result["monotonic_seconds"])
                self.assertEqual(result["metrics"]["task_count"], 1)
                self.assertGreater(result["metrics"]["mapping_count"], 0)
                self.assertEqual(result["metrics"]["disk_inodes"], 2)
                with self.assertRaisesRegex(RuntimeError, "does not belong"):
                    scope.execute("resource_details", {"pgid": child.pid, "token": "wrong"})
            finally:
                child.terminate()
                child.wait(timeout=5)
                child.stdout.close()


if __name__ == "__main__":
    unittest.main()

