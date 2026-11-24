"""Run installed pressure/soak cases and archive package and deployment identities."""
import argparse
from contextlib import redirect_stdout
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path

import yaml
import reliability_harness
import reliability_benchmark
from reliability_harness.cli import main as harness
from reliability_benchmark.cli import cases, main as benchmark


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sglang", "vllm"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    relative = "sglang/airr20/native-tp2.yaml" if args.engine == "sglang" else "vllm/airr20/pp2.yaml"
    template = yaml.safe_load(resources.files("reliability_harness").joinpath("templates/" + relative).read_text())
    if args.engine == "vllm":
        template["launch"]["env"]["CUDA_VISIBLE_DEVICES"] = "6,7"
    deployment = out / "deployment.yaml"
    deployment.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    selected = {key: value for key, value in sorted(cases().items())
                if key.startswith("c4-") or (args.engine == "sglang" and key.startswith("c2-"))}
    manifest = {"engine": args.engine, "packages": {
        name: {"version": metadata.version(dist), "file": module.__file__}
        for name, dist, module in (("harness", "inference-reliability-harness", reliability_harness),
                                   ("benchmark", "inference-reliability-benchmark", reliability_benchmark))},
        "template_sha256": hashlib.sha256(deployment.read_bytes()).hexdigest(),
        "cases": {key: hashlib.sha256(value.read_bytes()).hexdigest() for key, value in selected.items()}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    with (out / "operations.json").open("w") as sink, redirect_stdout(sink):
        assert harness(["operations", "--template", str(deployment)]) == 0
    for case in selected.values():
        with resources.as_file(case) as path:
            assert harness(["validate", "--template", str(deployment), str(path)]) == 0

    smoke = {"schema_version": 1, "id": "pressure-soak-environment-smoke", "engine_policy": "require_ready",
             "tasks": {"start": {"operation_id": "stream.start", "arguments": {
                 "text": "Count 1, 2, 3,", "max_new_tokens": 8, "ignore_eos": True}, "timeout": 90},
                 "end": {"operation_id": "stream.collect", "arguments": {
                     "handle_id": {"ref": "/current/start/output/handle_id"}}, "timeout": 90},
                 "metrics": {"operation_id": "inference.metrics", "timeout": 30}},
             "flow": ["start", "end", "metrics"], "criteria": {"complete": {"jq":
                 '.runs.end[0].output as $e | $e.rid==.runs.start[0].output.rid and $e.rid_consistent and '
                 '$e.done and $e.error==null and $e.finish_type=="length" and $e.completion_tokens==8'},
                 "metrics": {"jq": '.runs.metrics[0].output as $m | ($m.running|length)>0 and '
                            '($m.waiting|length)>0 and ($m.kv_used_ratio|length)>0'}}}
    first, restart = out / "smoke.yaml", out / "smoke-restart.yaml"
    first.write_text(yaml.safe_dump(smoke, sort_keys=False))
    smoke["engine_policy"] = "restart"
    restart.write_text(yaml.safe_dump(smoke, sort_keys=False))
    if harness(["run", "--template", str(deployment), "--case", str(first), "--case", str(restart),
                "--output-dir", str(out / "environment")]):
        return 1
    session = json.loads((out / "environment/session.json").read_text())
    assert all(run["verdict"] is True for run in session["runs"]), session
    assert len({run["pgid"] for run in session["runs"]}) == 2
    assert all(e["remaining"] == 0 for e in session["environment"] if e["event"] == "release")
    return benchmark(["run", *selected, "--template", str(deployment), "--output-dir", str(out / "suite")])


if __name__ == "__main__":
    raise SystemExit(main())
