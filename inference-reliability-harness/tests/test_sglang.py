import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from reliability_harness.sglang import (generate, kill_group, kill_rank, rank_status, read_topology, schedulers,
                                        submit_scale_down, wait_rank_status, wait_topology)


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_injection_reports_selected_workers_and_confirmed_signals(self):
        workers = [{"pid": pid, "pgid": 14, "title": title, "start_time": pid + 3} for pid, title in
                   [(28, "sglang::scheduler_DP4_TP1"), (16, "sglang::scheduler_DP6_TP0"),
                    (20, "sglang::scheduler_DP4_TP0"), (11, "sglang::scheduler")]]
        for first, last, delivered in [
            ("SIGKILL", "SIGKILL", [20, 28]), ("SIGKILL", None, [20]), (None, "SIGKILL", [28]),
        ]:
            with self.subTest(first=first, last=last):
                scope = AsyncMock(side_effect=[workers, {"signal": first}, {"signal": last}])
                result = await kill_group({"dp_rank": 4}, SimpleNamespace(target=SimpleNamespace(pgid=14, scope=scope)))
                self.assertEqual(result["signalled_pids"], delivered)
                self.assertEqual([r["pid"] for r in result["rows"]], [20, 28])
                self.assertEqual([r["dp_rank"] for r in result["rows"]], [4, 4])
                self.assertEqual(scope.await_args_list, [call("members"), *[
                    call("signal_process", member=worker, signal="SIGKILL", allow_exited=True)
                    for worker in [workers[2], workers[0]]]])
        for replies, error in [
            ([[]], "no matching schedulers"),
            ([workers, {"signal": None}, {"signal": None}], "exited before"),
            ([workers, {"signal": "SIGKILL"}, PermissionError("access denied")], "access denied"),
        ]:
            scope = AsyncMock(side_effect=replies)
            with self.subTest(error=error), self.assertRaisesRegex((OSError, RuntimeError), error):
                await kill_group({"dp_rank": 4}, SimpleNamespace(target=SimpleNamespace(pgid=14, scope=scope)))

    async def test_scheduler_titles_and_ambiguous_rank(self):
        titles = ("sglang::scheduler", "sglang::scheduler_DP2_TP1", "sglang::scheduler_DP2_TP0",
                  "sglang::scheduler_DP1", "sglang::scheduler_MOE_DP0_TP0", "sglang::schedulerX_DP0")
        members = [{"pid": i + 100, "pgid": 42, "title": title, "start_time": i}
                   for i, title in enumerate(titles)]
        target = SimpleNamespace(scope=AsyncMock(return_value=members), pgid=42)
        ctx = SimpleNamespace(target=target)
        observed = await schedulers({}, ctx)
        self.assertEqual(observed["count"], 5)
        self.assertEqual([(row["dp_rank"], row["pid"]) for row in observed["rows"]],
                         [(1, 103), (2, 101), (2, 102), (None, 100), (None, 104)])
        for rank, count in [(2, 2), (0, 0)]:
            with self.assertRaisesRegex(RuntimeError, f"DP{rank} has {count} matching schedulers"):
                await kill_rank({"dp_rank": rank}, ctx)
        self.assertEqual(target.scope.await_args_list, [call("members")] * 3)


def status(request_id, error=None):
    return {"status_code": 200, "body": {"schema_version": 1, "total_engines": 1,
            "engines": [{"id": 0, "status": "healthy"}], "last_ft_request_id": request_id, "ft_error": error}}


class TopologyTests(unittest.IsolatedAsyncioTestCase):
    async def test_replies_expose_observed_rank_tokens_and_control_ids(self):
        ctx = SimpleNamespace(target=object())
        args = {"dp_rank": 0, "text": "go", "max_new_tokens": 2, "temperature": 0}
        observations = [
            (200, {"meta_info": {"dp_rank": 2, "completion_tokens": 2}, "output_ids": [11, 21]}),
            (503, {"message": "routed_dp_rank=3 is not active"}),
            (503, {"detail": "fault_tolerance_paused"}),
            (503, {"detail": "unknown"}),
        ]
        for (status_code, body), expected in zip(observations, [
            (2, 2, [11, 21], None, None),
            (None, None, None, "inactive_rank", 3),
            (None, None, None, "paused", None),
            (None, None, None, None, None),
        ]):
            with self.subTest(body=body), patch("reliability_harness.net.http_request",
                                                return_value={"status_code": status_code, "body": body}):
                out = await generate(args, ctx)
                self.assertEqual(tuple(out[k] for k in ("dp_rank", "completion_tokens", "output_ids",
                                                        "error_kind", "error_dp_rank")), expected)
        for body in ({}, {"request_id": "earlier"}):
            with self.subTest(body=body), patch("reliability_harness.net.http_request",
                                                return_value={"status_code": 202, "body": body}):
                out = await submit_scale_down({"removed_dp_ranks": [1]}, ctx)
                self.assertEqual(out["acknowledged_request_id"], body.get("request_id"))
                self.assertNotEqual(out["acknowledged_request_id"], out["request_id"])

    async def test_integral_yaml_numbers_select_the_rank_and_send_integer_engine_fields(self):
        ctx = SimpleNamespace(target=object())
        with patch("reliability_harness.net.http_request", return_value=status(None)) as http:
            for result in (await rank_status({"dp_rank": 0.0}, ctx),
                           await wait_rank_status({"dp_rank": 0.0, "until_status": "healthy", "wait_seconds": 5}, ctx)):
                self.assertEqual(result, {"id": 0, "status": "healthy"})
                self.assertIs(type(result["id"]), int)
            await generate({"dp_rank": 1.0, "text": "go", "temperature": 0, "max_new_tokens": 2.0}, ctx)
            payload = http.await_args.args[3]
            self.assertIs(type(payload["routed_dp_rank"]), int)
            self.assertIs(type(payload["sampling_params"]["max_new_tokens"]), int)
            await submit_scale_down({"removed_dp_ranks": [1.0]}, ctx)
            self.assertIs(type(http.await_args.args[3]["params"]["removed_dp_ranks"][0]), int)

    async def test_boolean_topology_version_and_count_cannot_stand_for_one(self):
        for field in ("schema_version", "total_engines"):
            reply = status(None)
            reply["body"][field] = True
            with self.subTest(field=field), patch("reliability_harness.net.http_request", return_value=reply):
                with self.assertRaisesRegex(ValueError, "invalid FT topology"):
                    await read_topology(object())

    async def test_previous_request_cannot_complete_the_current_request(self):
        with patch("reliability_harness.net.http_request", side_effect=[status("old"), status("current")]) as http:
            observed = await wait_topology({"request_id": "current", "states": {"0": "healthy"}, "wait_seconds": 5},
                                           SimpleNamespace(target=object()))
        self.assertEqual(http.await_count, 2)
        self.assertTrue(observed["matched"])
        self.assertEqual(observed["last_ft_request_id"], "current")

    async def test_correlated_control_error_preserves_topology_and_fails_match(self):
        for reason, kind in (("rejected", None),
                             ("scale_down_requires_unresolved_expected_dp_fault", "no_failed_rank")):
            with self.subTest(reason=reason), patch("reliability_harness.net.http_request",
                                                     return_value=status("current", reason)) as http:
                observed = await wait_topology(
                    {"request_id": "current", "states": {"0": "healthy"}, "wait_seconds": 5},
                    SimpleNamespace(target=object()))
                self.assertEqual(http.await_count, 1)
                self.assertFalse(observed["matched"])
                self.assertEqual(observed["states"], {"0": "healthy"})
                self.assertEqual(observed["ft_error"], reason)
                self.assertEqual(observed["error_kind"], kind)
