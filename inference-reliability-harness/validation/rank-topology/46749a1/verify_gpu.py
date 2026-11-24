"""Verify this archive's two single-fault GPU runs with the installed Harness."""
from hashlib import sha256
import json
from pathlib import Path
import shlex
from zipfile import ZipFile

import yaml
from reliability_harness.evaluation import replay
from reliability_harness.formats import validators


ROOT = Path(__file__).resolve().parent
CASE_ID = "fault-kill-pause-scale-down"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_inputs():
    case_file = ROOT / f"{CASE_ID}.yaml"
    wheel_dir = ROOT / "wheels"
    benchmark, = wheel_dir.glob("inference_reliability_benchmark-*.whl")
    harness, = wheel_dir.glob("inference_reliability_harness-*.whl")
    inputs = [case_file, ROOT / "dp4.yaml", ROOT / "dp8.yaml", benchmark, harness]
    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in inputs}
    assert read(ROOT / "inputs.json") == hashes, "input manifest mismatch"
    with ZipFile(benchmark) as wheel:
        assert wheel.read("reliability_benchmark/cases/" + case_file.name) == case_file.read_bytes()
    return yaml.safe_load(case_file.read_bytes()), hashes


def checked_tokens(run):
    output = run["output"]
    body = output["body"]
    rank = run["arguments"]["dp_rank"]
    assert output["status_code"] == 200
    assert rank == output["dp_rank"] == body["meta_info"]["dp_rank"]
    ids = body["output_ids"]
    assert output["output_ids"] == ids and len(ids) == 10 and all(type(i) is int for i in ids)
    return rank, ids


def verify_run(folder, size, case, hashes):
    results = folder / "results"
    session = read(results / "session.json")
    template = ROOT / f"dp{size}.yaml"
    assert session["deployment"]["sha256"] == hashes[template.name]
    row, = session["runs"]
    assert row["verdict"] is True and session.get("error") is None
    assert read(results / "score.json") == {"total": 1, "passed": 1, "failed": 0, "undetermined": 0, "score": 1}
    result = read(results / row["result"])
    record = result["record"]
    validators()["result"].validate(result)
    assert record["criteria"] == case["criteria"] and record["case_id"] == case["id"] == CASE_ID
    assert record["deployment"] == session["deployment"] and record["run_id"] == row["run_id"]
    assert replay(result) == result and result["verdict"] is True and record["error"] is None
    criteria = {k: v["value"] for k, v in record["criterion_results"].items()}
    assert criteria.keys() == case["criteria"].keys() and len(criteria) == 9
    assert all(value is True for value in criteria.values()), criteria

    runs = record["runs"]
    ranks = runs["layout"][0]["output"]["ranks"]
    assert ranks == list(range(size))
    baseline = dict(checked_tokens(run) for run in runs["baseline"])
    assert len(runs["baseline"]) == len(baseline) == size and set(baseline) == set(ranks)
    victim = runs["kill1"][0]["output"]
    removed = victim["dp_rank"]
    assert removed == ranks[1] and victim["signal"] == "SIGKILL" and victim["signalled_pids"]
    expected = [rank for rank in ranks if rank != removed]
    for run in runs["survivor"]:
        rank, tokens = checked_tokens(run)
        assert tokens == baseline[rank], f"DP{rank} token drift"
    assert [r["arguments"]["dp_rank"] for r in runs["survivor"]] == expected

    paused = runs["paused"][0]["output"]
    rejected, = runs["rejected"]
    assert (paused["status_code"], paused["error_kind"]) == (503, "paused")
    assert paused["body"]["message"] == "fault_tolerance_paused"
    inactive = rejected["output"]
    assert rejected["arguments"]["dp_rank"] == removed
    assert (inactive["status_code"], inactive["error_kind"], inactive["error_dp_rank"]) == (503, "inactive_rank", removed)
    assert inactive["body"]["message"] == f"routed_dp_rank={removed} is not active"
    submit, = runs["submit"]
    receipt = submit["output"]
    request_id = receipt["request_id"]
    assert submit["arguments"]["removed_dp_ranks"] == [removed] and receipt["status_code"] == 202
    assert request_id and request_id == receipt["acknowledged_request_id"] == receipt["body"]["request_id"]
    final, = runs["final"]
    ft = final["output"]
    assert final["arguments"]["request_id"] == request_id == ft["last_ft_request_id"] == ft["body"]["last_ft_request_id"]
    assert ft["ft_error"] is None and ft["matched"] is True
    assert ft["states"] == {str(r): "dead" if r == removed else "healthy" for r in ranks}

    start, release = (e for e in session["environment"] if e["event"] in ("start", "release"))
    pgid = start["pgid"]
    assert row["pgid"] == pgid == release["pgid"] and release["remaining"] == 0
    assert release["borrowed_container_running"]
    snapshots = [json.loads(line)["groups"] for line in (folder / "processes.jsonl").read_text().splitlines()]
    assert snapshots[-1] == {} and all(set(g).issubset({str(pgid)}) for g in snapshots)
    samples = [g[str(pgid)] for g in snapshots if g]
    launch = yaml.safe_load(template.read_bytes())["launch"]
    assert all(shlex.split(s["command"]) == launch["argv"] for s in samples)
    before = {str(r["dp_rank"]): r["pid"] for r in runs["count_before"][0]["output"]["rows"]}
    after = {str(r["dp_rank"]): r["pid"] for r in runs["count_final"][0]["output"]["rows"]}
    assert sorted(map(int, before)) == ranks and sorted(map(int, after)) == expected
    assert any(s["schedulers"] == before for s in samples) and any(s["schedulers"] == after for s in samples)
    return {"verdict": True, "rank_ids": ranks, "baseline": list(baseline), "survivor": expected,
            "removed": removed, "request_id": request_id, "criterion_results": criteria,
            "release": release, "observations": len(snapshots)}


def main():
    case, hashes = verify_inputs()
    report = {d: verify_run(ROOT / d, n, case, hashes) for d, n in (("four", 4), ("eight", 8))}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
