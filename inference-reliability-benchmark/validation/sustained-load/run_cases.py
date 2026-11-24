"""Exercise installed load operations and benchmark criteria on a managed GPU service."""
import argparse
from contextlib import redirect_stdout
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path

import yaml
from reliability_harness.cli import main as harness, save_json
from reliability_harness.evaluation import replay
from reliability_benchmark.cli import cases, score


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sglang", "vllm"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    relative = "sglang/airr20/native-tp2.yaml" if args.engine == "sglang" else "vllm/airr20/pp2.yaml"
    template = yaml.safe_load(resources.files("reliability_harness").joinpath("templates/" + relative).read_text())
    devices = ["4", "5"] if args.engine == "sglang" else ["6", "7"]
    template["launch"]["env"].update(CUDA_VISIBLE_DEVICES=",".join(devices), TMPDIR="/tmp/reliability-load-20261122")
    if args.engine == "vllm":
        template["launch"]["container"] = "reliability-vllm-load-20261122"
        template["launch"]["endpoint"] = "http://{container_ip}:6357"
    deployment = out / "deployment.yaml"
    deployment.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    selected = ["sustained-load-stability"]
    catalog = cases()
    inputs = out / "inputs"
    inputs.mkdir()
    manifest = {"engine": args.engine, "packages": {
        name: metadata.version(name) for name in ("inference-reliability-harness", "inference-reliability-benchmark")},
        "template_sha256": hashlib.sha256(deployment.read_bytes()).hexdigest(), "cases": {}}
    paths = []
    for name in selected:
        original = catalog[name].read_bytes()
        path = inputs / (name + ".yaml")
        if name == "sustained-load-stability":
            case = yaml.safe_load(original)
            case["tasks"]["configuration"]["arguments"]["value"].update(
                paths=["/tmp/reliability-load-20261122"], gpu_ids=devices,
                exclusive_cgroup=True, exclusive_netns=True)
            path.write_text(yaml.safe_dump(case, sort_keys=False, allow_unicode=True), encoding="utf-8")
        else:
            path.write_bytes(original)
        manifest["cases"][name] = {"packaged_sha256": hashlib.sha256(original).hexdigest(),
                                    "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        paths.append(path)
    save_json(out / "manifest.json", manifest)
    with (out / "operations.json").open("w", encoding="utf-8") as sink, redirect_stdout(sink):
        assert harness(["operations", "--template", str(deployment)]) == 0
    assert harness(["validate", "--template", str(deployment), *map(str, paths)]) == 0
    options = ["run", "--template", str(deployment), "--output-dir", str(out / "suite")]
    for path in paths:
        options += ["--case", str(path)]
    assert harness(options) == 0
    session = json.loads((out / "suite/session.json").read_text())
    assert len(session["runs"]) == len(selected)
    for row in session["runs"]:
        result = json.loads((out / "suite" / row["result"]).read_text())
        repeated = replay(result)
        assert repeated["verdict"] == result["verdict"]
        assert repeated["record"]["criterion_results"] == result["record"]["criterion_results"]
    summary = score(session, out / "suite")
    save_json(out / "suite/score.json", summary)
    print(json.dumps(summary), flush=True)
    assert session["release"]["remaining"] == 0, session["release"]
    return 0 if summary["passed"] == summary["total"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
