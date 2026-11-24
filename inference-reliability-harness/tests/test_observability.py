import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from reliability_harness import _linux_scope
from reliability_harness.api import default_registry
from reliability_harness.observability import METRICS, parse_gauges


class PublicGauges(unittest.TestCase):
    def test_series_remain_separate_and_missing_is_not_zero(self):
        body = '# HELP example\nsglang:num_running_reqs{dp="0"} 8\nsglang:num_running_reqs{dp="1"} 2\nsglang:token_usage{dp="0"} 8e-1\n'
        result = parse_gauges(body, METRICS["sglang"])
        self.assertEqual(result["running"], [{"labels": 'dp="0"', "value": 8},
                                            {"labels": 'dp="1"', "value": 2}])
        self.assertEqual(result["waiting"], [])
        self.assertEqual(result["kv_used_ratio"][0]["value"], .8)

    def test_nonfinite_and_negative_metrics_are_not_observations(self):
        for value in ("NaN", "+Inf", "-1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_gauges(f"vllm:num_requests_waiting {value}", METRICS["vllm"])

    def test_installed_adapter_selects_its_engine_gauges(self):
        for engine, names in METRICS.items():
            op = default_registry(operation_adapter=engine).resolve("inference.metrics")
            body = f'{names["running"]} 1\n{names["waiting"]} 3\n{names["kv_used_ratio"]} 0.9\n'
            with patch("reliability_harness.net.http_request", AsyncMock(return_value={"status_code": 200, "body": body})):
                out = asyncio.run(op.handler({}, SimpleNamespace(target=object())))
            self.assertEqual(out["waiting"][0]["value"], 3)
            with patch("reliability_harness.net.http_request", AsyncMock(return_value={"status_code": 404, "body": "missing"})):
                with self.assertRaisesRegex(ValueError, "HTTP 200"):
                    asyncio.run(op.handler({}, SimpleNamespace(target=object())))


@unittest.skipUnless(sys.platform == "linux", "requires /proc")
class ScopedProcessSamples(unittest.TestCase):
    def test_real_sample_observes_only_the_owned_group(self):
        token = "resource-sample-test"
        code = "import os,time; files=[open('/dev/null') for _ in range(20)]; print('ready',flush=True); time.sleep(30)"
        child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                 stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, "RELIABILITY_HARNESS_GROUP": token})
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            sample = _linux_scope.execute("resources", {"pgid": child.pid, "token": token})
            self.assertEqual([row["pid"] for row in sample["processes"]], [child.pid])
            self.assertGreaterEqual(sample["fds"], 23)
            self.assertGreater(sample["rss_bytes"], 0)
            self.assertEqual(sample["threads"], 1)
            with self.assertRaisesRegex(RuntimeError, "does not belong"):
                _linux_scope.execute("resources", {"pgid": child.pid, "token": "wrong"})
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()
