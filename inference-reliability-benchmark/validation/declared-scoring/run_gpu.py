"""Run installed Benchmark CLI against an existing, managed GPU deployment."""
import argparse
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path
import subprocess
import sys

import yaml
import jq

from reliability_benchmark.cli import cases
from reliability_benchmark.scoring import score
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sglang", "vllm"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--resource-dir", default="/tmp/reliability-load-20261122",
                        help="Existing service-owned directory inside the target container")
    args = parser.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    relative = "sglang/airr20/native-tp2.yaml" if args.engine == "sglang" else "vllm/airr20/pp2.yaml"
    source_template = resources.files("reliability_harness").joinpath("templates/" + relative)
    template = yaml.safe_load(source_template.read_text(encoding="utf-8"))
    devices = ["4", "5"] if args.engine == "sglang" else ["6", "7"]
    template["launch"]["env"].update(CUDA_VISIBLE_DEVICES=",".join(devices), TMPDIR=args.resource_dir)
    if args.engine == "vllm":
        template["launch"]["container"] = "reliability-vllm-load-20261122"
        template["launch"]["endpoint"] = "http://{container_ip}:6357"
    deployment = out / "deployment.yaml"
    deployment.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    manifest = {"engine": args.engine, "packages": {
        name: metadata.version(name) for name in ("inference-reliability-harness", "inference-reliability-benchmark")},
        "template_sha256": hashlib.sha256(deployment.read_bytes()).hexdigest(), "cases": {}}
    inputs = out / "inputs"
    inputs.mkdir()
    catalog = cases()
    paths = []
    for source_id in ("c3-01-short-exits-during-decode", "c3-04-close-one-connection", "sustained-load-stability"):
        original = catalog[source_id].read_bytes()
        case = yaml.safe_load(original)
        if source_id == "sustained-load-stability":
            case["id"] = "authored-sustained-stability"
            assert case["id"] not in catalog
            case["tasks"]["configuration"]["arguments"]["value"].update(
                paths=[args.resource_dir], gpu_ids=devices,
                exclusive_cgroup=True, exclusive_netns=True)
        path = inputs / (case["id"] + ".yaml")
        path.write_text(yaml.safe_dump(case, sort_keys=False, allow_unicode=True), encoding="utf-8")
        manifest["cases"][case["id"]] = {"source_id": source_id,
            "packaged_sha256": hashlib.sha256(original).hexdigest(),
            "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        paths.append(path)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    bin_dir = Path(sys.executable).parent
    for name, command in (
        ("operations.json", [str(bin_dir / "reliability-harness"), "operations", "--template", str(deployment)]),
        ("validate.log", [str(bin_dir / "reliability-benchmark"), "validate", *map(str, paths), "--template", str(deployment)]),
        ("run.log", [str(bin_dir / "reliability-benchmark"), "run", *map(str, paths), "--template", str(deployment),
                     "--output-dir", str(out / "suite")]),
    ):
        print(json.dumps({"stage": name, "command": command}), flush=True)
        with (out / name).open("w", encoding="utf-8") as sink:
            subprocess.run(command, check=True, stdout=sink, stderr=subprocess.STDOUT)
    session = json.loads((out / "suite/session.json").read_text())
    assert len(session["runs"]) == len(paths) and "error" not in session
    assert session["release"]["remaining"] == 0
    replays = out / "replayed"
    replays.mkdir()
    transforms = []
    for path, row in zip(paths, session["runs"]):
        result_path = out / "suite" / row["result"]
        result = json.loads(result_path.read_text())
        validators()["result"].validate(result)
        assert result["record"]["error"] is None, result["record"]["error"]
        case = yaml.safe_load(path.read_text())
        assert result["record"].get("metadata") == case.get("metadata")
        assert replay(result) == result
        subprocess.run([str(bin_dir / "reliability-harness"), "replay", str(result_path),
                        "--output", str(replays / row["result"])], check=True)
        assert json.loads((replays / row["result"]).read_text()) == result
        for task_id, runs in result["record"]["runs"].items():
            for index, run in enumerate(runs):
                if run["operation_id"] == "kernel.transform" and "output" in run:
                    arguments = run["arguments"]
                    values = jq.compile(arguments["jq"]).input_value(arguments["value"]).all()
                    assert values == [run["output"]], (row["result"], task_id, index)
                    transforms.append({"result": row["result"], "task": task_id, "index": index,
                                       "equal": True})
    calculated = score(session, out / "suite")
    assert calculated == json.loads((out / "suite/score.json").read_text())
    assert calculated["total"] == 20 and len(calculated["items"]) == 18
    assert {item["case"] for item in calculated["items"]} == {"authored-sustained-stability"}
    (out / "transform-recalculation.json").write_text(json.dumps(transforms, indent=2), encoding="utf-8")
    (out / "verified.json").write_text(json.dumps({
        "schema_valid": True, "metadata_preserved": True, "replay_equal": True,
        "score_equal": True, "unregistered_case_id": "authored-sustained-stability",
        "release": session["release"], "score": calculated}, indent=2), encoding="utf-8")
    print(json.dumps(calculated), flush=True)


if __name__ == "__main__":
    main()
