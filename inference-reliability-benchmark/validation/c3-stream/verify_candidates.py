"""Run the C3 YAMLs against a controlled native HTTP/SSE service with and without one defect."""
import argparse
import json
import select
import socket
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from importlib.resources import as_file

from reliability_benchmark.cli import cases
from reliability_harness import Harness
from reliability_harness.api import default_registry
from reliability_harness.environment import Target
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


class FixtureEnvironment:
    def __init__(self, endpoint):
        self.target = Target(endpoint)

    async def initialize(self):
        pass

    async def ensure(self, policy):
        assert policy == "require_ready"
        return self.target

    async def release(self):
        pass


def response_item(rid, budget, finish="length", prompt_tokens=7):
    return {"text": "x", "meta_info": {"id": rid, "completion_tokens": budget,
            "finish_reason": {"type": finish} if finish else None, "prompt_tokens": prompt_tokens}}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, case, mode):
        super().__init__(("127.0.0.1", 0), Handler)
        self.case, self.defect = case, mode == "negative"
        self.natural_first = mode == "natural_first"
        self.owner_done = Event()
        self.active, self.finished = {}, {}
        self.lock, self.action, self.closed = Lock(), Event(), Event()
        self.requests = []
        self.counter = 0

    def record(self, **entry):
        with self.lock:
            self.counter += 1
            self.requests.append({"sequence": self.counter, **entry})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def event(self, item):
        value = item if isinstance(item, str) else json.dumps(item)
        self.wfile.write(f"data: {value}\n\n".encode("utf-8"))
        self.wfile.flush()

    def refuse(self, reason):
        self.reply(400, {"error": {"message": reason}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s, rid = self.server, body["rid"]
        s.record(path=self.path, rid=rid, stream=bool(body.get("stream")))
        if self.path == "/abort_request":
            assert body.get("abort_all") is False
            with s.lock:
                if rid in s.active:
                    s.active[rid].set()
            s.action.set()
            self.reply(200, {})
            return
        if self.path != "/generate":
            self.send_error(404)
            return
        if isinstance(rid, list):
            if len(set(rid)) != len(rid):
                s.action.set()
                self.refuse("Duplicate request IDs detected within the request")
                return
            if s.case == 10 and s.defect and s.action.is_set():
                self.refuse("Duplicate request ID detected: c3-10-x")
                return
            params = body["sampling_params"]
            items = [response_item(r, params[i]["max_new_tokens"]) for i, r in enumerate(rid)]
            if s.case == 9 and s.defect and rid[0] == "c3-09-a":
                items.reverse()
            self.reply(200, items)
            return
        params = body["sampling_params"]
        budget = params["max_new_tokens"]
        if params["temperature"] < 0:
            s.action.set()
            self.refuse("temperature must be a non-negative finite number")
            return
        with s.lock:
            live, prior = rid in s.active, s.finished.get(rid)
        if live and not (s.case == 6 and s.defect):
            self.refuse(f"Duplicate request ID detected: {rid}")
            return
        if body.get("stream"):
            self.serve_stream(rid, budget)
            return
        if s.case == 7 and s.defect and prior:
            self.refuse(f"Duplicate request ID detected: {rid}")
            return
        if s.case == 8 and s.defect and prior:
            self.reply(200, prior)
            return
        count = len(body.get("input_ids", ())) or 7
        if s.case == 2 and rid.endswith("mixed"):
            s.action.set()
            if s.defect:
                count -= 1
        self.reply(200, response_item(rid, budget, prompt_tokens=count))

    def serve_stream(self, rid, budget):
        s = self.server
        control = Event()
        with s.lock:
            s.active[rid] = control
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            if s.natural_first and budget == 4:
                s.action.set()
                assert s.owner_done.wait(8)
            if budget >= 32:
                self.event(response_item(rid, 8, None))
            if s.case == 4 and budget == 1024:
                # The client closes an actual TCP connection. No abort HTTP request is sent.
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    readable, _, _ = select.select([self.connection], [], [], 0.1)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        s.record(event="peer_closed", rid=rid)
                        s.closed.set()
                        return
                raise RuntimeError("disconnect was not observed")
            if s.case == 4 and budget == 256:
                assert s.closed.wait(8)
            if s.case in (1, 2, 3, 5, 6, 7, 11) and budget >= 32:
                assert s.action.wait(8), "awaited operation did not arrive"
            early = control.is_set()
            if s.case == 3 and s.defect and budget == 192:
                early = True
            finish = "abort" if early else "length"
            tokens = 10 if early else budget
            if s.case == 1 and s.defect and budget == 256:
                tokens = 64
            if s.case == 5 and s.defect and budget == 256:
                self.event({"error": "sampling validation leaked into neighboring stream"})
            if s.case == 11 and s.defect and budget == 1024:
                finish = None  # DONE still arrives, but the abort terminal reason is lost.
            item = response_item(rid, tokens, finish)
            with s.lock:
                s.active.pop(rid, None)
                s.finished[rid] = item
            self.event(item)
            if not (s.case == 4 and s.defect and budget == 256):
                self.event("[DONE]")
            if s.natural_first and budget == 1024:
                s.owner_done.set()
            if s.case == 1 and budget == 4:
                s.action.set()
        finally:
            with s.lock:
                s.active.pop(rid, None)


# Each defective target changes an externally visible outcome; criterion names are from the YAMLs.
NEGATIVE = {
    1: ("long_complete", "long terminates at 64 instead of 256"),
    2: ("mixed_prompt_length", "mixed reports 2047 instead of 2048 input tokens"),
    3: ("right_complete", "cancel middle also aborts right"),
    4: ("witness_complete", "witness EOF without DONE after peer disconnect"),
    5: ("witness_complete", "invalid sampling emits an error into witness SSE"),
    6: ("collision_rejected", "same live rid gets HTTP 200 while original remains cancellable"),
    7: ("new_complete", "same rid rejected after acknowledged abort terminal"),
    8: ("new_complete", "new request gets prior 11-token result for budget 3"),
    9: ("first_ordered", "first batch returns two valid items in reverse order"),
    10: ("repair_ordered", "repair rejected because rejected duplicate rid was retained"),
    11: ("abort_observed", "long emits DONE with no abort terminal reason after targeted abort"),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    out = parser.parse_args().output
    out.mkdir(parents=True, exist_ok=True)
    summary = []
    with zipfile.ZipFile(out / "records.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for case_id, resource in sorted(cases().items()):
            if not case_id.startswith("c3-"):
                continue
            path = Path(case_id + ".yaml")
            number = int(path.stem.split("-")[1])
            criterion, change = NEGATIVE[number]
            row = {"case": path.stem, "minimal_negative": change, "negative_criterion": criterion}
            modes = ["positive", "negative"]
            if number == 11:
                modes.append("natural_first")
            for label in modes:
                with Server(number, label) as server:
                    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
                    worker.start()
                    try:
                        env = FixtureEnvironment(f"http://127.0.0.1:{server.server_port}")
                        with Harness(env, default_registry()) as session:
                            with as_file(resource) as packaged:
                                result = session.run(packaged)
                    finally:
                        server.shutdown()
                        worker.join()
                    validators()["result"].validate(result)
                    assert result["record"]["criterion_results"] == replay(result)["record"]["criterion_results"]
                    archive.writestr(f"{path.stem}/{label}.json", json.dumps(result, ensure_ascii=False, indent=2))
                    archive.writestr(f"{path.stem}/{label}-http-events.json", json.dumps(server.requests, indent=2))
                    checks = result["record"]["criterion_results"]
                    expected = {"positive": True, "negative": False, "natural_first": None}[label]
                    if result["verdict"] is not expected or checks[criterion]["value"] is not expected:
                        raise AssertionError((path.stem, label, result["record"]["error"], checks))
                    row[label] = result["verdict"]
            summary.append(row)
            print(path.stem, "positive=true, negative=false", flush=True)
    if set(NEGATIVE) != {int(row["case"].split("-")[1]) for row in summary}:
        raise AssertionError("case set differs from fixture coverage")
    (out / "verification.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

