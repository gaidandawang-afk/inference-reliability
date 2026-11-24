from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import unittest

from reliability_harness.environment import Target
from reliability_harness.evaluation import replay
from test_cases import run_case


class StreamServer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def event(self, value):
        data = json.dumps(value) if isinstance(value, dict) else value
        self.wfile.write(f"data: {data}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/abort_request":
            self.server.cancelled_rid = payload["rid"]
            self.server.commands.append(dict(payload))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self.server.control.set()
            return
        if self.path != "/generate":
            self.send_error(404)
            return
        rid = payload["rid"]
        budget = payload["sampling_params"]["max_new_tokens"]
        self.server.starts.append(rid)
        trial = len(self.server.starts)
        self.server.control.clear()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()

        def chunk(tokens, finish_type=None):
            return {"text": "continued", "meta_info": {
                "id": rid, "completion_tokens": tokens,
                "finish_reason": {"type": finish_type} if finish_type else None,
            }}

        if trial in (2, 3):
            self.event(chunk(64))
            if not self.server.control.wait(timeout=4):
                return
        abort = self.server.cancelled_rid == rid and not self.server.ignore_abort
        self.event(chunk(65 if abort else budget, "abort" if abort else "length"))
        self.event("[DONE]")


class ExplicitCancellation(unittest.TestCase):
    def exercise(self, ignore_abort):
        with ThreadingHTTPServer(("127.0.0.1", 0), StreamServer) as server:
            server.control = Event()
            server.starts, server.commands = [], []
            server.cancelled_rid, server.ignore_abort = None, ignore_abort
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_case("stream-explicit-cancel", Target(f"http://127.0.0.1:{server.server_port}"))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(server.commands), 2)
        self.assertNotIn(server.commands[0]["rid"], server.starts)
        self.assertEqual(server.commands[1], {"rid": server.starts[2], "abort_all": False})
        return result

    def test_terminal_identity_token_budget_and_done(self):
        good = self.exercise(ignore_abort=False)
        self.assertIs(good["verdict"], True, good["record"]["error"])
        for key, value in (("rid_consistent", False), ("done", False), ("error", "stream failed"),
                           ("completion_tokens", 1024), ("finish_type", "length")):
            with self.subTest(key=key):
                result = deepcopy(good)
                result["record"]["runs"]["target_end"][0]["output"][key] = value
                self.assertIs(replay(result)["record"]["criterion_results"]["target_terminal"]["value"], False)

    def test_accepted_abort_with_no_effect(self):
        result = self.exercise(ignore_abort=True)
        self.assertIs(result["verdict"], False)
        checks = result["record"]["criterion_results"]
        self.assertIs(checks["target_correct_control"]["value"], True)
        self.assertIs(checks["target_terminal"]["value"], False)
        self.assertEqual(result["record"]["runs"]["probe"], [])


if __name__ == "__main__":
    unittest.main()
