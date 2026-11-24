"""Drive packaged C3-04 through a controlled SSE service using two pinned vLLM methods.

Usage: python vllm_6587.py VLLM_GIT_CHECKOUT NEW_OUTPUT_DIR
The service models the HTTP consequences of an uncaught exception in the output loop.
"""
import __future__
import argparse
import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import as_file
import json
from pathlib import Path
import subprocess
from threading import Event, Thread
from types import SimpleNamespace

from reliability_benchmark.cli import cases
from reliability_harness import Harness
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


PARENT = "7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a"
MERGE = "3f8d42c81fe8d3842a9e05c9f5d98290b7f79736"
CASE = "c3-04-close-one-connection"


def load_method(repo, commit, path, cls, name):
    source = subprocess.check_output(["git", "-C", str(repo), "show", f"{commit}:{path}"])
    tree = ast.parse(source)
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls)
    method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == name)
    node = ast.Module(body=[method], type_ignores=[])
    namespace = {"SequenceStatus": SimpleNamespace(RUNNING="RUNNING")}
    exec(compile(node, f"{commit}:{path}", "exec", flags=__future__.annotations.compiler_flag), namespace)
    return namespace[name]


def late_output(repo, commit, site):
    if site == "single_step":
        process = load_method(repo, commit, "vllm/engine/output_processor/single_step.py",
                              "SingleStepOutputProcessor", "_process_sequence_group_outputs")
        group = SimpleNamespace(get_seqs=lambda status: [], get_finished_seqs=lambda: [],
                                sampling_params=SimpleNamespace(use_beam_search=False))
        output = SimpleNamespace(samples=[SimpleNamespace(parent_seq_id=17)])
        return lambda: process(SimpleNamespace(), group, output)
    process = load_method(repo, commit, "vllm/engine/async_llm_engine.py",
                          "RequestTracker", "process_request_output")
    tracker = SimpleNamespace(_request_streams={})
    output = SimpleNamespace(request_id="removed-request", finished=False)
    return lambda: process(tracker, output)


class StreamPeer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def event(self, value):
        payload = value if isinstance(value, str) else json.dumps(value)
        self.wfile.write(f"data: {payload}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        server = self.server
        if self.path != "/generate":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        rid = request["rid"]
        budget = request["sampling_params"]["max_new_tokens"]
        if budget == 4:
            if not server.processed.wait(10):
                self.send_error(504)
                return
            if server.failure is not None:
                self.send_error(503, "output loop stopped")
                return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def tokens(count, reason):
            self.event({"text": "x", "meta_info": {"id": rid, "completion_tokens": count,
                        "finish_reason": {"type": reason} if reason else None}})

        if budget > 4:
            tokens(8, None)
        if budget == 1024:
            self.connection.settimeout(10)
            if self.connection.recv(1) != b"":
                raise ValueError("expected peer EOF on the target connection")
            server.closed_rid = rid
            try:
                server.process_late()
            except KeyError as exc:
                server.failure = {"type": "KeyError", "key": exc.args[0]}
            server.processed.set()
            return
        if not server.processed.wait(10) or server.failure is not None:
            return
        tokens(budget, "length")
        self.event("[DONE]")


def exercise(repo, dest, commit, site):
    with ThreadingHTTPServer(("127.0.0.1", 0), StreamPeer) as server:
        server.process_late = late_output(repo, commit, site)
        server.processed = Event()
        server.closed_rid = server.failure = None
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            template = dest / "endpoint.yaml"
            template.write_text(f"adapter: linux\nlaunch: {{endpoint: 'http://127.0.0.1:{server.server_port}'}}\n"
                                "ready: {path: /health, status_code: 200, timeout: 5}\n", encoding="utf-8")
            with as_file(cases()[CASE]) as case, Harness.start(template) as harness:
                result = harness.run(case)
        finally:
            server.shutdown()
            worker.join()

    record = result["record"]
    validators()["result"].validate(result)
    assert result == replay(result)
    assert server.closed_rid == record["runs"]["closed"][0]["output"]["rid"]
    assert server.processed.is_set()
    expected = commit == MERGE
    assert server.failure == (None if expected else
                              {"type": "KeyError", "key": 17 if site == "single_step" else "removed-request"})
    checks = record["criterion_results"]
    assert checks["witness_complete"]["value"] is expected
    assert checks["probe_open"]["value"] is expected
    assert checks["probe_complete"]["value"] is (True if expected else None)
    assert checks["closed_right_connection"]["value"] is True and result["verdict"] is expected
    (dest / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return {"commit": commit, "method": site, "exception": server.failure,
            "witness_complete": checks["witness_complete"]["value"], "probe_open": checks["probe_open"]["value"],
            "probe_complete": checks["probe_complete"]["value"], "verdict": result["verdict"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vllm", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    rows = []
    for site in ("single_step", "request_tracker"):
        for commit in (PARENT, MERGE):
            dest = args.output_dir / f"{site}-{commit[:8]}"
            dest.mkdir()
            rows.append(exercise(args.vllm, dest, commit, site))
    (args.output_dir / "comparison.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
