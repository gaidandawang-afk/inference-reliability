"""Validate installed C3 cases and run them on one managed SGLang deployment."""
import argparse
from contextlib import asynccontextmanager, redirect_stdout
import hashlib
from importlib import metadata, resources
import itertools
import json
from pathlib import Path

import httpx
import yaml
import reliability_harness
import reliability_benchmark
from reliability_harness import net
from reliability_harness.cli import main as harness
from reliability_benchmark.cli import cases, main as benchmark


class Capture(httpx.AsyncByteStream):
    def __init__(self, stream, sink):
        self.stream, self.sink = stream, sink

    async def __aiter__(self):
        async for chunk in self.stream:
            self.sink.write(chunk)
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    template = out / "deployment.yaml"
    template.write_bytes(resources.files("reliability_harness").joinpath(
        "templates/sglang/airr20/native-tp2.yaml").read_bytes())
    selected = {key: value for key, value in sorted(cases().items()) if key.startswith("c3-")}
    manifest = {"packages": {name: {"version": metadata.version(dist), "file": module.__file__}
                for name, dist, module in (
                    ("harness", "inference-reliability-harness", reliability_harness),
                    ("benchmark", "inference-reliability-benchmark", reliability_benchmark))},
                "template_sha256": hashlib.sha256(template.read_bytes()).hexdigest(),
                "cases": {key: hashlib.sha256(value.read_bytes()).hexdigest()
                          for key, value in selected.items()}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    with (out / "operations.json").open("w") as sink, redirect_stdout(sink):
        assert harness(["operations", "--template", str(template)]) == 0
    for case in selected.values():
        with resources.as_file(case) as path:
            assert harness(["validate", "--template", str(template), str(path)]) == 0

    # Probe real generation before and after restart; the suite then uses a fresh session.
    smoke = {"schema_version": 1, "id": "sglang-native-smoke", "engine_policy": "require_ready",
             "tasks": {"probe": {"operation_id": "harness.net.http_request", "timeout": 90,
                       "arguments": {"method": "POST", "path": "/generate", "body": {
                           "text": "Count 1, 2, 3,", "rid": "native-smoke",
                           "sampling_params": {"temperature": 0, "max_new_tokens": 4,
                                               "ignore_eos": True}}}}},
             "flow": ["probe"], "criteria": {name: {"eq": [{"ref": path}, expected]}
                 for name, path, expected in (
                     ("http", "/runs/probe/0/output/status_code", 200),
                     ("rid", "/runs/probe/0/output/body/meta_info/id", "native-smoke"),
                     ("tokens", "/runs/probe/0/output/body/meta_info/completion_tokens", 4),
                     ("finish", "/runs/probe/0/output/body/meta_info/finish_reason/type", "length"))}}
    first, restart = out / "smoke.yaml", out / "smoke-restart.yaml"
    first.write_text(yaml.safe_dump(smoke, sort_keys=False))
    smoke["engine_policy"] = "restart"
    restart.write_text(yaml.safe_dump(smoke, sort_keys=False))
    if harness(["run", "--template", str(template), "--case", str(first), "--case", str(restart),
                "--output-dir", str(out / "environment")]):
        return 1
    session = json.loads((out / "environment/session.json").read_text())
    assert all(run["verdict"] is True for run in session["runs"]), session
    assert len({run["pgid"] for run in session["runs"]}) == 2
    assert [e["event"] for e in session["environment"]] == ["start", "ready", "release"] * 2
    assert all(e["remaining"] == 0 for e in session["environment"] if e["event"] == "release")

    raw = out / "http"
    raw.mkdir()
    sequence, original = itertools.count(1), net.open_response

    @asynccontextmanager
    async def capture(target, method, path, *body, **kwargs):
        async with original(target, method, path, *body, **kwargs) as response:
            if path not in ("/generate", "/abort_request"):
                yield response
                return
            prefix = raw / f"{next(sequence):03d}"
            prefix.with_suffix(".json").write_text(json.dumps({
                "path": path, "method": method, "status": response.status_code,
                "request": json.loads(response.request.content), "headers": dict(response.headers)}, indent=2))
            with prefix.with_suffix(".body").open("wb") as sink:
                response.stream = Capture(response.stream, sink)
                yield response

    net.open_response = capture
    try:
        return benchmark(["run", *selected, "--template", str(template),
                          "--output-dir", str(out / "suite")])
    finally:
        net.open_response = original


if __name__ == "__main__":
    raise SystemExit(main())
