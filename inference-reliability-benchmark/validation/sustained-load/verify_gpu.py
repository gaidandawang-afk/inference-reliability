"""Check archived GPU observations and replay their recorded criteria."""
import argparse
import hashlib
import json
from pathlib import Path

from reliability_benchmark.scoring import score
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


def verify(root):
    report = {"wheels": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob("*.whl")}, "engines": {}}
    for engine in ("sglang", "vllm"):
        folder = root / engine
        session = json.loads((folder / "suite/session.json").read_text())
        assert session["release"]["remaining"] == 0
        manifest = json.loads((folder / "manifest.json").read_text())
        assert hashlib.sha256((folder / "deployment.yaml").read_bytes()).hexdigest() == manifest["template_sha256"]
        rows = []
        for run in session["runs"]:
            path = folder / "suite" / run["result"]
            result = json.loads(path.read_text())
            validators()["result"].validate(result)
            repeated = replay(result)
            record = result["record"]
            assert repeated["verdict"] == result["verdict"]
            assert repeated["record"]["criterion_results"] == record["criterion_results"]
            case_id = record["case_id"]
            assert hashlib.sha256((folder / "inputs" / (case_id + ".yaml")).read_bytes()).hexdigest() == manifest["cases"][case_id]["input_sha256"]
            runs = record["runs"]
            row = {"case": case_id, "run_id": record["run_id"], "verdict": result["verdict"],
                   "criteria": record["criterion_results"], "error": record["error"]}
            if "load_end" in runs:
                load = runs["load_end"][0]["output"]
                row.update(duration_seconds=load["ended_at"] - load["started_at"], planned=load["planned_count"],
                           sent=load["sent_count"], completed=sum(q["done"] and q["error"] is None for q in load["requests"]),
                           prompt_tokens=sorted({q["prompt_tokens"] for q in load["requests"] if q["prompt_tokens"] is not None}))
            if "pressure" in runs:
                row["pressure_peaks"] = {name: max((g["value"] for sample in runs["pressure"] for g in sample["output"][name]), default=None)
                                         for name in ("running", "waiting", "kv_used_ratio")}
            if "sample" in runs:
                row["resource_samples"] = len(runs["sample"])
                row["baseline_sources"] = runs["baseline"][0]["output"]["sources"]
                row["sample_errors"] = [sample["output"]["errors"] for sample in runs["sample"] if sample["output"]["errors"]]
                row["service_values"] = runs["service_values"][0]["output"]
            rows.append(row)
        calculated = score(session, folder / "suite")
        assert calculated == json.loads((folder / "suite/score.json").read_text())
        report["engines"][engine] = {"cases": rows, "score": calculated, "release": session["release"]}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = verify(args.directory)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
