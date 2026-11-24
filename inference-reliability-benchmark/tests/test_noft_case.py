import asyncio
from copy import deepcopy
from http.server import ThreadingHTTPServer
from importlib.resources import as_file
import json
from threading import Event, Thread
import unittest

from reliability_benchmark.cli import cases
from reliability_harness.api import default_registry
from reliability_harness.evaluation import evaluate, replay
from reliability_harness.execution import execute
from reliability_harness.planning import build
from test_cases import RankTarget
from test_stream_case import StreamServer


class NoFTService(StreamServer):
    def reply(self, status, body):
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self):
        assert self.path == "/generate"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        primary = min(self.server.target.ranks)
        assert body["routed_dp_rank"] == primary
        if not body.get("stream"):
            self.reply(200, {"meta_info": {"dp_rank": primary, "completion_tokens": 10},
                             "output_ids": self.server.reference})
            return
        assert body["sampling_params"] == {"temperature": 0, "max_new_tokens": 400, "ignore_eos": True}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        meta = {"id": body["rid"], "dp_rank": self.server.decode_rank, "completion_tokens": 1}
        self.event({"text": "a", "meta_info": meta, "output_ids": [9]})
        if self.server.decode_rank != primary:
            return
        if not self.server.target.kill_seen.wait(3):
            return
        meta.update(completion_tokens=400, finish_reason={"type": self.server.finish_type})
        self.event({"text": "continued", "meta_info": meta, "output_ids": [9] * self.server.id_count})
        self.event("[DONE]")


class NativeInFlight(unittest.TestCase):
    def exercise(self, *, ranks=range(4), rank=None, workers=1, id_count=400, finish_type="length"):
        class Target(RankTarget):
            async def scope(self, action, **fields):
                result = await super().scope(action, **fields)
                if action == "signal_process":
                    self.kill_seen.set()
                return result

        target = Target(ranks, workers_per_rank=workers)
        target.kill_seen = Event()
        with ThreadingHTTPServer(("127.0.0.1", 0), NoFTService) as server:
            server.decode_rank = min(ranks) if rank is None else rank
            server.id_count = id_count
            server.finish_type = finish_type
            server.reference = list(range(100, 110))
            server.target = target
            target.endpoint = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                with as_file(cases()["fault-kill-noft-native-inflight"]) as path:
                    plan, bindings = build(path, default_registry())
                record = asyncio.run(execute(plan, bindings, target))
            finally:
                server.shutdown()
                thread.join()
        return {"record": record, "verdict": evaluate(plan["criteria"], record)}

    def test_original_stream_and_dp0_probe_survive_the_selected_fault(self):
        result = self.exercise()
        self.assertIs(result["verdict"], True, result["record"]["error"])
        self.assertEqual(result["record"]["runs"]["kill"][0]["output"]["dp_rank"], 1)
        self.assertEqual(replay(result), result)
        for task, path, bad, criterion in (
            ("terminal", ["rid_consistent"], False, "original_stream_completed"),
            ("terminal", ["finish_type"], "abort", "original_stream_completed"),
            ("after", ["rows", 1, "dp_rank"], 1, "remaining_schedulers"),
            ("probe", ["output_ids", 1], 99, "survivor_tokens"),
        ):
            with self.subTest(task=task, field=path):
                altered = deepcopy(result)
                field = altered["record"]["runs"][task][0]["output"]
                for key in path[:-1]:
                    field = field[key]
                field[path[-1]] = bad
                self.assertIs(replay(altered)["record"]["criterion_results"][criterion]["value"], False)

    def test_decode_on_wrong_rank_blocks_the_kill(self):
        result = self.exercise(rank=2)
        self.assertIs(result["record"]["criterion_results"]["original_decoding"]["value"], False)
        self.assertEqual(result["record"]["runs"]["kill"], [])

    def test_fault_that_aborts_the_original_request_is_measured(self):
        result = self.exercise(finish_type="abort")
        self.assertIs(result["record"]["criterion_results"]["signalled_peer"]["value"], True)
        self.assertIs(result["record"]["criterion_results"]["original_stream_completed"]["value"], False)
        self.assertIs(result["verdict"], False)

    def test_terminal_reports_400_tokens_but_delivers_only_399_ids(self):
        result = self.exercise(id_count=399)
        self.assertIs(result["record"]["criterion_results"]["original_stream_completed"]["value"], False)
        self.assertEqual(result["record"]["runs"]["probe"], [])

    def test_sparse_routes_and_multiple_workers(self):
        ranks = (31, 4, 7, 19, 25, 14, 8, 2)
        result = self.exercise(ranks=ranks, workers=2)
        self.assertIs(result["verdict"], True, result["record"]["error"])
        runs = result["record"]["runs"]
        self.assertEqual(runs["terminal"][0]["output"]["dp_rank"], 2)
        self.assertEqual(runs["kill"][0]["output"]["dp_rank"], 4)
        self.assertEqual(len(runs["kill"][0]["output"]["signalled_pids"]), 2)
        runs["after"][0]["output"]["rows"][-1]["pid"] += 1
        self.assertIs(replay(result)["record"]["criterion_results"]["remaining_schedulers"]["value"], False)

    def test_single_route_cannot_run_peer_fault(self):
        result = self.exercise(ranks=(11,))
        self.assertIs(result["verdict"], False)
        self.assertEqual(result["record"]["runs"]["kill"], [])
