import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Event, Thread
import unittest

from reliability_harness import Harness
from reliability_harness.api import default_registry
from reliability_harness.formats import DocumentError
from reliability_harness.planning import build


class Service(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/engine/health":
            self.reply(204)
        elif self.path == "/engine/v1/fault_tolerance/status":
            self.reply(503, b'{"detail":"paused"}')
        elif self.path.startswith("/engine/number/"):
            self.reply(503, b'{"value": ' + self.path.split("/")[-1].encode() + b'}')
        else:
            self.reply(404, b"unknown path")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/engine/generate":
            if type(body["routed_dp_rank"]) is not int or type(body["sampling_params"]["max_new_tokens"]) is not int:
                self.reply(400, b"expected integer rank and token budget")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            event = {"meta_info": {"id": body["rid"], "completion_tokens": 1}, "text": "a"}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            if self.server.aborted.wait(timeout=5):
                event["meta_info"]["finish_reason"] = {"type": "abort"}
                self.wfile.write(f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode())
        elif self.path == "/engine/abort_request":
            self.server.aborted.set()
            self.reply(200, json.dumps(body).encode())
        elif self.path == "/engine/echo?rank=1":
            self.reply(202, json.dumps({"received": body}).encode())
        else:
            self.reply(404)


class NetworkOperationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.case = Path(directory.name) / "case.yaml"
        self.template = Path(directory.name) / "template.yaml"
        server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        server.aborted = Event()
        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.template.write_text(dedent(f"""\
            adapter: linux
            launch: {{endpoint: 'http://127.0.0.1:{server.server_port}/engine'}}
            ready: {{path: /health, status_code: 204}}
        """), encoding="utf-8")

    def write_case(self, yaml):
        self.case.write_text("schema_version: 1\nid: network\nengine_policy: require_ready\n" + dedent(yaml),
                             encoding="utf-8")

    def test_raw_http_and_engine_reply_observe_same_service(self):
        self.write_case("""
            tasks:
              raw: {operation_id: harness.net.http_request, arguments: {method: GET, path: /v1/fault_tolerance/status}}
              ft: {operation_id: ft.status, arguments: {dp_rank: 0}, on_error: continue}
              text: {operation_id: harness.net.http_request, arguments: {method: GET, path: /missing}}
              empty: {operation_id: harness.net.http_request, arguments: {method: GET, path: /health}}
              post: {operation_id: harness.net.http_request, arguments: {method: POST, path: '/echo?rank=1', body: null}}
            flow: [raw, ft, text, empty, post]
            criteria:
              reports_error: {eq: [{ref: /runs/raw/0/output/body/detail}, paused]}
        """)
        with Harness.start(self.template) as session:
            result = session.run(self.case)
        self.assertIs(result["verdict"], True)
        runs = result["record"]["runs"]
        self.assertEqual(runs["raw"][0]["output"], {"status_code": 503, "body": {"detail": "paused"}})
        self.assertIn("503", runs["ft"][0]["error"]["message"])
        self.assertEqual(runs["text"][0]["output"], {"status_code": 404, "body": "unknown path"})
        self.assertEqual(runs["empty"][0]["output"], {"status_code": 204, "body": None})
        self.assertEqual(runs["post"][0]["output"], {"status_code": 202, "body": {"received": None}})

    def test_stream_remains_open_for_control_and_collection(self):
        self.write_case("""
            tasks:
              start: {operation_id: stream.start, timeout: 3, arguments: {text: go, dp_rank: 0.0, max_new_tokens: 20.0}}
              read: {operation_id: stream.await_tokens, arguments: {handle_id: {ref: /current/start/output/handle_id}, min_tokens: 1}}
              abort: {operation_id: stream.abort, arguments: {rid: {ref: /current/start/output/rid}}}
              collect: {operation_id: stream.collect, arguments: {handle_id: {ref: /current/start/output/handle_id}}}
            flow: [start, read, abort, collect]
            criteria:
              reply: {eq: [{ref: /runs/abort/0/output/body/rid}, {ref: /runs/start/0/output/rid}]}
              terminal: {eq: [{ref: /runs/collect/0/output/finish_type}, abort]}
              end: {eq: [{ref: /runs/collect/0/output/done}, true]}
        """)
        with Harness.start(self.template) as session:
            result = session.run(self.case)
        self.assertIs(result["verdict"], True, result["record"]["error"])
        self.assertEqual(result["record"]["runs"]["read"][0]["output"]["completion_tokens"], 1)

    def test_foreign_urls_rejected_during_planning(self):
        for path in ("http://elsewhere/api", "//elsewhere/api", "/\\elsewhere", "/path#fragment"):
            with self.subTest(path=path):
                self.write_case(f"""
                    tasks:
                      read: {{operation_id: harness.net.http_request, arguments: {{method: GET, path: {json.dumps(path)} }} }}
                    flow: read
                    criteria: {{ok: true}}
                """)
                with self.assertRaisesRegex(DocumentError, "/arguments/path"):
                    build(self.case, default_registry())

    def test_terminal_newline_in_method_or_path_fails_during_planning(self):
        for field, value in (("method", "GET\n"), ("path", "/health\n")):
            args = {"method": "GET", "path": "/health", field: value}
            with self.subTest(field=field):
                self.write_case(f"""
                    tasks:
                      read: {{operation_id: harness.net.http_request, arguments: {json.dumps(args)} }}
                    flow: read
                    criteria: {{ok: true}}
                """)
                with self.assertRaisesRegex(DocumentError, f"/arguments/{field}"):
                    build(self.case, default_registry())

    def test_unrepresentable_json_numbers_preserve_error_status_and_original_text(self):
        with Harness.start(self.template) as session:
            for number in ("NaN", "Infinity", "-Infinity", "1e9999", "2.5"):
                with self.subTest(number=number):
                    self.write_case(f"""
                        tasks:
                          read: {{operation_id: harness.net.http_request, arguments: {{method: GET, path: /number/{number} }} }}
                        flow: read
                        criteria: {{received: {{eq: [{{ref: /runs/read/0/output/status_code}}, 503]}}}}
                    """)
                    result = session.run(self.case)
                    self.assertIs(result["verdict"], True, result["record"]["error"])
                    body = {"value": 2.5} if number == "2.5" else '{"value": ' + number + '}'
                    self.assertEqual(result["record"]["runs"]["read"][0]["output"], {"status_code": 503, "body": body})

    def test_parent_segments_must_remain_within_the_endpoint_path(self):
        self.write_case("""
            tasks:
              escape: {operation_id: harness.net.http_request, on_error: continue, arguments: {method: GET, path: /../other}}
              encoded: {operation_id: harness.net.http_request, on_error: continue, arguments: {method: GET, path: '/%2e%2e%2fother'}}
              health: {operation_id: harness.net.http_request, arguments: {method: GET, path: /unused/../health}}
              query: {operation_id: harness.net.http_request, arguments: {method: GET, path: '/missing?text=/../../other'}}
            flow: [escape, encoded, health, query]
            criteria: {health: {eq: [{ref: /runs/health/0/output/status_code}, 204]}}
        """)
        with Harness.start(self.template) as session:
            result = session.run(self.case)
        self.assertIs(result["verdict"], True, result["record"]["error"])
        runs = result["record"]["runs"]
        for task in ("escape", "encoded"):
            self.assertIn("escapes the target endpoint prefix", runs[task][0]["error"]["message"])
        self.assertEqual(runs["query"][0]["output"]["status_code"], 404)
