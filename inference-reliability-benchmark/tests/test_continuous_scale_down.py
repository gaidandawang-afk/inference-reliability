import asyncio
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import as_file
import json
from threading import Event, Thread
import unittest

from reliability_benchmark.cli import cases
from reliability_harness import evaluation, execution, planning
from reliability_harness.api import default_registry
from reliability_harness.formats import validators
from test_cases import RankTarget


class ContinuousTarget(RankTarget):
    def __init__(self, ranks=range(4), *, workers_per_rank=1, wrong_tokens_after=None, replace_spare=False):
        super().__init__(ranks, workers_per_rank=workers_per_rank)
        self.wrong_tokens_after = wrong_tokens_after
        self.replace_spare = replace_spare
        self.requests = []

    async def scope(self, action, **args):
        observation = await super().scope(action, **args)
        if action == "members" and self.replace_spare and self.dead:
            spare = max(self.ranks)
            for row in observation:
                if row["title"] == f"sglang::scheduler_DP{spare}":
                    row["pid"] += 1000
        return observation

    def reply(self, method, path, body):
        if path == "/v1/fault_tolerance/apply":
            ranks = body["params"]["removed_dp_ranks"]
            assert set(ranks) == self.dead - self.removed
            self.removed.update(ranks)
            self.control_id = body["request_id"]
            self.requests.append((ranks, self.control_id))
            return {"status_code": 202, "body": {"request_id": self.control_id}}
        response = super().reply(method, path, body)
        if path == "/generate" and response["status_code"] == 200 and len(self.removed) == self.wrong_tokens_after:
            response["body"]["output_ids"][-1] = 42
        return response

    def run_continuous(self):
        fixture = self
        finished = Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.reply_json(None)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not body.get("stream"):
                    self.reply_json(body)
                    return
                assert body["routed_dp_rank"] == min(fixture.ranks)
                assert body["sampling_params"]["max_new_tokens"] == 400
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                event = {"text": " So", "meta_info": {"id": body["rid"], "completion_tokens": 1,
                         "dp_rank": body["routed_dp_rank"], "finish_reason": None}}
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
                self.wfile.flush()
                finished.wait(timeout=10)

            def reply_json(self, body):
                reply = fixture.reply(self.command, self.path, body)
                data = json.dumps(reply["body"]).encode()
                self.send_response(reply["status_code"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with as_file(cases()["fault-kill-pause-continuous-scale-down"]) as path:
            plan, bindings = planning.build(path, default_registry())
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            self.endpoint = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                record = asyncio.run(execution.execute(plan, bindings, self))
            finally:
                finished.set()
                server.shutdown()
                thread.join()
        result = {"record": record, "verdict": evaluation.evaluate(plan["criteria"], record)}
        validators()["result"].validate(result)
        return result


class ContinuousScaleDown(unittest.TestCase):
    def test_removes_every_peer_in_the_original_inventory(self):
        for ranks, workers in ((range(4), 1), (range(8), 1), ([11, 2, 42], 2)):
            with self.subTest(ranks=ranks, workers=workers):
                target = ContinuousTarget(ranks, workers_per_rank=workers)
                result = target.run_continuous()
                self.assertIs(result["verdict"], True, result["record"])
                self.assertEqual(evaluation.replay(result), result)
                order = sorted(ranks)
                self.assertEqual([removed for removed, _ in target.requests], [[r] for r in order[1:]])
                self.assertEqual(len({rid for _, rid in target.requests}), len(order) - 1)
                self.assertEqual(result["record"]["runs"]["last_schedulers"][0]["output"]["count"], workers)
                for n, observed in enumerate(result["record"]["runs"]["recovered"], start=1):
                    expected = {str(r): "dead" if r in order[1:n + 1] else "healthy" for r in ranks}
                    self.assertEqual(observed["output"]["states"], expected)
                    self.assertEqual(observed["output"]["last_ft_request_id"], target.requests[n - 1][1])

    def test_intermediate_evidence_is_rejudged_offline(self):
        target = ContinuousTarget()
        result = target.run_continuous()
        self.assertIs(result["verdict"], True, result["record"]["error"])
        changes = [
            ("decode", 1, "dp_rank", 1, "decoding_before_fault"),
            ("incident", 1, "states", {"0": "healthy", "1": "dead", "2": "dead", "3": "unhealthy"}, "fault_observed"),
            ("recovered", 1, "last_ft_request_id", target.requests[0][1], "topology_restored"),
            ("blocked", 2, "error_kind", "inactive_rank", "admission_paused"),
            ("recovered", 2, "ft_error", "control_failed", "topology_restored"),
            ("last_schedulers", 0, "count", 2, "last_rank_owns_original_workers"),
        ]
        for task, ordinal, field, value, criterion in changes:
            with self.subTest(task=task, field=field):
                changed = deepcopy(result)
                changed["record"]["runs"][task][ordinal]["output"][field] = value
                computed = evaluation.replay(changed)
                self.assertIs(computed["record"]["criterion_results"][criterion]["value"], False)
                self.assertIs(computed["verdict"], False)

        changed = deepcopy(result)
        first, second = changed["record"]["runs"]["submit"][:2]
        second["output"]["request_id"] = second["output"]["acknowledged_request_id"] = first["output"]["request_id"]
        self.assertIs(evaluation.replay(changed)["record"]["criterion_results"]["controls_accepted"]["value"], False)

        for task in ("stream", "decode", "kill", "incident", "close", "schedulers",
                     "blocked", "submit", "recovered", "survivor"):
            with self.subTest(missing=task):
                missing = deepcopy(result)
                missing["record"]["runs"][task].pop(1)
                rejudged = evaluation.replay(missing)
                self.assertIsNone(rejudged["record"]["criterion_results"]["all_rounds_observed"]["value"])
                self.assertIsNone(rejudged["verdict"], rejudged["record"]["criterion_results"])

        for task in ("layout", "baseline"):
            with self.subTest(missing=task):
                missing = deepcopy(result)
                missing["record"]["runs"][task].clear()
                self.assertIsNone(evaluation.replay(missing)["verdict"])

    def test_missing_second_round_schedulers_stops_recovery_and_further_injection(self):
        class MissingSecondInventory(ContinuousTarget):
            async def scope(self, action, **args):
                if action == "members" and len(self.dead) == 2:
                    raise RuntimeError("scheduler inventory unavailable")
                return await super().scope(action, **args)

        target = MissingSecondInventory()
        result = target.run_continuous()
        self.assertEqual(result["record"]["error"]["code"], "operation_error")
        self.assertIsNone(result["record"]["criterion_results"]["fault_observed"]["value"])
        self.assertIsNone(result["verdict"])
        self.assertEqual(target.dead, {1, 2})
        self.assertEqual([ranks for ranks, _ in target.requests], [[1]])

    def test_two_ranks_cannot_remove_two_peers(self):
        target = ContinuousTarget([7, 31])
        result = target.run_continuous()
        self.assertIs(result["verdict"], False)
        self.assertIs(result["record"]["criterion_results"]["repeated_loss_possible"]["value"], False)
        self.assertEqual(target.dead, set())
        self.assertEqual(target.requests, [])

    def test_replacement_of_an_untargeted_eighth_worker_prevents_scale_down(self):
        target = ContinuousTarget(range(8), replace_spare=True)
        result = target.run_continuous()
        self.assertIs(result["verdict"], False)
        self.assertIs(result["record"]["criterion_results"]["fault_observed"]["value"], False)
        self.assertEqual(target.dead, {1})
        self.assertEqual(target.requests, [])

    def test_second_round_wrong_last_token_prevents_third_fault(self):
        target = ContinuousTarget(wrong_tokens_after=2)
        result = target.run_continuous()
        self.assertIs(result["verdict"], False)
        self.assertIs(result["record"]["criterion_results"]["survivor_tokens"]["value"], False)
        self.assertIsNone(result["record"]["error"])
        self.assertEqual(target.dead, {1, 2})
