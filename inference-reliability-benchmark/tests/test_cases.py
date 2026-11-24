from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import as_file
import json
from threading import Thread
import unittest

from reliability_benchmark.cli import cases
from reliability_harness import Harness
from reliability_harness.api import default_registry
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


class FixtureEnvironment:
    def __init__(self, target):
        self.target = target

    async def initialize(self):
        pass

    async def ensure(self, policy):
        assert policy in ("require_ready", "isolated", "restart")
        return self.target

    async def release(self):
        pass


def run_case(case, target):
    with as_file(cases()[case]) as file, Harness(FixtureEnvironment(target), default_registry()) as session:
        result = session.run(file)
    validators()["result"].validate(result)
    return result


class RankTarget:
    """Independent service responses and scheduler inventory for a chosen set of DP IDs."""
    def __init__(self, ranks=range(4), *, workers_per_rank=1):
        self.ranks = tuple(ranks)
        self.workers_per_rank = workers_per_rank
        self.killed_pids = set()
        self.pgid = None
        self.dead = set()
        self.removed = set()
        self.control_id = None
        self.control_error = None
        self.fail_baseline = None

    def row(self, rank, worker=0):
        pid = 100 + rank * self.workers_per_rank + worker
        title = f"sglang::scheduler_DP{rank}"
        if self.workers_per_rank > 1:
            title += f"_TP{worker}"
        return {"pid": pid, "pgid": 50, "title": title, "start_time": 900 + pid}

    async def scope(self, action, **args):
        if action == "members":
            rows = [self.row(r, w) for r in self.ranks for w in range(self.workers_per_rank)]
            return [member for member in rows if member["pid"] not in self.killed_pids]
        assert action == "signal_process" and args["signal"] == "SIGKILL"
        rank, = [r for r in self.ranks for w in range(self.workers_per_rank) if self.row(r, w) == args["member"]]
        pid = args["member"]["pid"]
        assert pid not in self.killed_pids
        self.killed_pids.add(pid)
        if all(self.row(rank, w)["pid"] in self.killed_pids for w in range(self.workers_per_rank)):
            self.dead.add(rank)
        return {"signal": "SIGKILL"}

    def reply(self, method, path, body):
        if path == "/v1/fault_tolerance/status":
            engines = [{"id": r, "status": "dead" if r in self.dead else
                        "unhealthy" if self.dead != self.removed else "healthy"} for r in self.ranks]
            return {"status_code": 200, "body": {"schema_version": 1, "total_engines": len(engines),
                    "engines": engines, "last_ft_request_id": self.control_id, "ft_error": self.control_error}}
        if path == "/v1/fault_tolerance/apply":
            self.control_id = body["request_id"]
            requested = set(body["params"]["removed_dp_ranks"])
            if requested == self.dead:
                self.removed = requested
            else:
                self.control_error = "scale_down_requires_unresolved_expected_dp_fault"
            return {"status_code": 202, "body": {"request_id": self.control_id,
                    "message": "Request accepted; poll /v1/fault_tolerance/status for updates."}}
        assert path == "/generate" and method == "POST"
        rank = body["routed_dp_rank"]
        if rank == self.fail_baseline:
            return {"status_code": 500, "body": {"detail": "bad baseline"}}
        if self.dead != self.removed:
            return {"status_code": 503, "body": {"message": "fault_tolerance_paused"}}
        if rank in self.removed:
            return {"status_code": 503, "body": {"detail": f"routed_dp_rank={rank} is not active"}}
        return {"status_code": 200, "body": {"meta_info": {"dp_rank": rank, "completion_tokens": 10},
                "output_ids": list(range(100 * rank, 100 * rank + 10))}}

    def run(self, case):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, body):
                reply = fixture.reply(self.command, self.path, body)
                data = json.dumps(reply["body"]).encode()
                self.send_response(reply["status_code"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.respond(None)

            def do_POST(self):
                self.respond(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            self.endpoint = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                return run_case(case, self)
            finally:
                server.shutdown()
                thread.join()


class FaultToleranceCases(unittest.TestCase):
    def test_membership_and_per_route_baseline_follow_observed_ranks(self):
        scenarios = [("healthy-scale-down-rejection", 0), ("fault-kill-pause-scale-down", 1),
                     ("fault-kill-pause-double-scale-down", 2)]
        for ranks, workers in ((range(4), 1), (range(8), 1), ((19, 3, 11, 8), 2)):
            ordered = sorted(ranks)
            for case, faults in scenarios:
                with self.subTest(ranks=ordered, workers=workers, case=case):
                    target = RankTarget(ranks, workers_per_rank=workers)
                    result = target.run(case)
                    self.assertIs(result["verdict"], True, result["record"]["error"])
                    self.assertEqual(replay(result), result)
                    self.assertEqual(target.dead, set(ordered[1:1 + faults]))
                    self.assertEqual(len(target.killed_pids), faults * workers)
                    if faults:
                        calls = result["record"]["runs"]
                        self.assertEqual([r["arguments"]["dp_rank"] for r in calls["baseline"]], ordered)
                        self.assertEqual([r["arguments"]["dp_rank"] for r in calls["survivor"]],
                                         [r for r in ordered if r not in target.dead])

    def test_fewer_than_required_roles_has_no_side_effects(self):
        for name, ranks in (("healthy-scale-down-rejection", [7]), ("fault-kill-pause-scale-down", [7]),
                            ("fault-kill-pause-double-scale-down", [3, 7])):
            with self.subTest(name=name):
                target = RankTarget(ranks, workers_per_rank=2)
                result = target.run(name)
                self.assertIs(result["record"]["criterion_results"]["enough_routes"]["value"], False)
                self.assertEqual(target.dead, set())
                self.assertIsNone(target.control_id)

    def test_wrong_tokens_on_an_additional_eighth_route_fail(self):
        class ChangedSurvivor(RankTarget):
            def reply(self, method, path, body):
                response = super().reply(method, path, body)
                if path == "/generate" and self.removed and body["routed_dp_rank"] == 7:
                    response["body"]["output_ids"][-1] += 1
                return response

        result = ChangedSurvivor(range(8)).run("fault-kill-pause-scale-down")
        self.assertIs(result["record"]["criterion_results"]["survivor_tokens"]["value"], False)
        self.assertIs(result["verdict"], False)

    def test_missing_baseline_and_known_token_mismatch_on_another_survivor(self):
        for case in ("fault-kill-pause-scale-down", "fault-kill-pause-double-scale-down"):
            with self.subTest(case=case):
                result = RankTarget().run(case)
                self.assertIs(result["verdict"], True)
                runs = result["record"]["runs"]
                runs["baseline"].pop(0)
                missing = replay(result)
                self.assertIsNone(missing["record"]["criterion_results"]["survivor_tokens"]["value"])
                self.assertIsNone(missing["verdict"])
                runs["survivor"][-1]["output"]["output_ids"][-1] += 1
                changed = replay(result)
                self.assertIs(changed["record"]["criterion_results"]["survivor_tokens"]["value"], False)
                self.assertIs(changed["verdict"], False)

    def test_unavailable_inventory_leaves_fault_criteria_undetermined(self):
        class UnavailableTarget(RankTarget):
            async def scope(self, action, **args):
                raise RuntimeError("inventory unavailable")

        for case in ("fault-kill-pause-scale-down", "fault-kill-pause-double-scale-down",
                     "healthy-scale-down-rejection"):
            with self.subTest(case=case):
                result = UnavailableTarget().run(case)
                self.assertIsNone(result["verdict"])
                self.assertEqual(result["record"]["error"]["code"], "operation_error")

    def test_single_loss_and_minimal_response_changes(self):
        result = RankTarget().run("fault-kill-pause-scale-down")
        self.assertIs(result["verdict"], True, result["record"]["error"])
        changes = [
            ("kill1", ["dp_rank"], 2, "first_fault"),
            ("count_fault1", ["rows", 1, "dp_rank"], 1, "first_fault"),
            ("count_final", ["rows", 2, "dp_rank"], 1, "control_completed"),
            ("final", ["last_ft_request_id"], "previous-request", "control_completed"),
            ("survivor", ["output_ids", -1], 42, "survivor_tokens"),
            ("survivor", ["dp_rank"], 2, "survivor_tokens"),
            ("rejected", ["error_kind"], "paused", "removed_routes"),
            ("rejected", ["error_dp_rank"], 2, "removed_routes"),
            ("submit", ["acknowledged_request_id"], "another-request", "control_accepted"),
        ]
        for task, path, value, criterion in changes:
            with self.subTest(task=task):
                sample = deepcopy(result)
                field = sample["record"]["runs"][task][0]["output"]
                for part in path[:-1]:
                    field = field[part]
                field[path[-1]] = value
                recalculated = replay(sample)
                self.assertIs(recalculated["record"]["criterion_results"][criterion]["value"], False)
                self.assertIs(recalculated["verdict"], False)

    def test_failed_baseline_prevents_injection(self):
        target = RankTarget(range(8))
        target.fail_baseline = 7
        result = target.run("fault-kill-pause-scale-down")
        self.assertIs(result["verdict"], False)
        self.assertEqual(target.dead, set())
        self.assertEqual(result["record"]["runs"]["submit"], [])

    def test_routed_http_200_with_no_generated_tokens_prevents_injection(self):
        class EmptyBaseline(RankTarget):
            def reply(self, method, path, body):
                response = super().reply(method, path, body)
                if path == "/generate" and body["routed_dp_rank"] == 2:
                    response["body"]["output_ids"] = []
                    response["body"]["meta_info"]["completion_tokens"] = 0
                return response

        target = EmptyBaseline()
        result = target.run("fault-kill-pause-scale-down")
        self.assertIs(result["record"]["criterion_results"]["baseline_routed"]["value"], False)
        self.assertEqual(result["record"]["runs"]["kill1"], [])
        self.assertFalse(target.dead)

    def test_double_loss_needs_the_second_fault_and_both_closed_routes(self):
        result = RankTarget().run("fault-kill-pause-double-scale-down")
        self.assertIs(result["verdict"], True, result["record"]["error"])
        result["record"]["runs"]["count_fault2"][0]["output"]["count"] = 3
        self.assertIs(replay(result)["record"]["criterion_results"]["second_fault"]["value"], False)
        result["record"]["runs"]["rejected"][1]["output"]["status_code"] = 200
        self.assertIs(replay(result)["record"]["criterion_results"]["removed_routes"]["value"], False)

    def test_healthy_requested_removal_reports_the_right_error(self):
        result = RankTarget().run("healthy-scale-down-rejection")
        self.assertIs(result["verdict"], True, result["record"]["error"])
        result["record"]["runs"]["decision"][0]["output"]["error_kind"] = None
        self.assertIs(replay(result)["record"]["criterion_results"]["control_rejected"]["value"], False)

    def test_unrelated_error_for_this_request_does_not_prove_healthy_rejection(self):
        class OtherControlError(RankTarget):
            def reply(self, method, path, body):
                response = super().reply(method, path, body)
                if path == "/v1/fault_tolerance/apply":
                    self.control_error = "another_control_error"
                return response

        result = OtherControlError().run("healthy-scale-down-rejection")
        self.assertIs(result["record"]["criterion_results"]["control_accepted"]["value"], True)
        self.assertIs(result["record"]["criterion_results"]["control_rejected"]["value"], False)

    def test_healthy_route_must_deliver_the_tokens_it_reports(self):
        result = RankTarget().run("healthy-scale-down-rejection")
        for task, criterion in [("before", "route_before"), ("after", "route_retained")]:
            with self.subTest(task=task):
                sample = deepcopy(result)
                sample["record"]["runs"][task][0]["output"]["output_ids"] = []
                self.assertIs(replay(sample)["record"]["criterion_results"][criterion]["value"], False)


if __name__ == "__main__":
    unittest.main()
