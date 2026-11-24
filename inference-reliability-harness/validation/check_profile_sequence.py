"""Verify a complete ten-case profile sequence from its portable evidence directory."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from jsonschema import Draft202012Validator
from reliability_harness.evaluation import lookup, replay
from reliability_harness.formats import read_yaml, validators


HEALTHY = "healthy-scale-down-rejection"
NOFT = "fault-kill-noft-native-inflight"
CONTINUOUS = "fault-kill-pause-continuous-scale-down"
SEQUENCE = ([HEALTHY, HEALTHY, NOFT] + [CONTINUOUS] * 3
            + ["fault-kill-pause-scale-down", "fault-kill-pause-double-scale-down",
               "stream-explicit-cancel", HEALTHY])


def read(path):
    return json.loads(path.read_bytes())


def load_inputs(folder):
    manifest = read(folder / "inputs.json")

    def verify_digest(path):
        name = path.relative_to(folder).as_posix()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest[name], name

    wheels = {}
    for package in ("benchmark", "harness"):
        wheel, = folder.glob(f"inference_reliability_{package}-*.whl")
        verify_digest(wheel)
        wheels[package] = wheel
    cases = {}
    with ZipFile(wheels["benchmark"]) as installed:
        for name in set(SEQUENCE):
            path = folder / "cases" / (name + ".yaml")
            assert path.read_bytes() == installed.read("reliability_benchmark/cases/" + path.name), path
            case, _ = read_yaml(path)
            validators()["case"].validate(case)
            assert case["id"] == name
            cases[name] = case
    mapping_file = folder / "deploy" / "lab-s-profiles.yaml"
    verify_digest(mapping_file)
    mapping, _ = read_yaml(mapping_file)
    templates = {}
    for profile, filename in mapping.items():
        path = mapping_file.parent / filename
        verify_digest(path)
        template, _ = read_yaml(path)
        assert template["engine_profile"] == profile, path
        templates[profile] = template
    # Export the definitions from the archived wheel so a changed operations.json
    # cannot silently select a different validator or binding.
    export = ("import sys; sys.path.insert(0, sys.argv[1]); "
              "from reliability_harness.cli import main; raise SystemExit(main(['operations']))")
    installed_catalog = json.loads(subprocess.check_output(
        [sys.executable, "-I", "-c", export, str(wheels["harness"].resolve())]))
    assert installed_catalog == read(folder / "operations.json"), "operation catalog differs from the archived wheel"
    return cases, mapping, templates, {op["operation_id"]: op for op in installed_catalog}


def process_samples(path):
    samples = defaultdict(list)
    groups = None
    order = []
    for line in path.read_text(encoding="utf-8").splitlines():
        sample = json.loads(line)
        groups = sample["groups"]
        assert len(groups) <= 1, "two services observed on the test port at once"
        for group, snapshot in groups.items():
            pgid = int(group)
            if not order or order[-1] != pgid:
                order.append(pgid)
            samples[pgid].append(snapshot)
    assert order and groups == {}, "incomplete process observation"
    return order, samples


def check_processes(pgid, argv, samples, runs):
    expected = {"ft": "--enable-fault-tolerance" in argv,
                "redundant_experts": int(argv[argv.index("--ep-num-redundant-experts") + 1]),
                "mem_fraction_static": float(argv[argv.index("--mem-fraction-static") + 1])}
    inventories = []
    for sample in samples:
        assert all(sample[key] == value for key, value in expected.items()), (pgid, sample, expected)
        inventories.append(sample["schedulers"])
    assert any(set(rows) == {"0", "1", "2", "3"} for rows in inventories), pgid
    for task, run in runs.items():
        out = run["output"]
        if run["operation_id"] == "rank.schedulers":
            rows = out["rows"]
            assert out["count"] == len(rows) and all(r["pgid"] == pgid for r in rows), (pgid, task)
            pids = {str(r["dp_rank"]): r["pid"] for r in rows}
            assert pids in inventories, (pgid, task, "rank inventory absent from independent samples", pids)
        if run["operation_id"] == "rank.kill":
            rank, pid = str(out["dp_rank"]), out["pid"]
            assert out["signal"] == "SIGKILL" and out["pgid"] == pgid, task
            before = next(i for i, rows in enumerate(inventories) if rows.get(rank) == pid)
            assert any("0" in rows and rank not in rows and pid not in rows.values()
                       for rows in inventories[before + 1:]), (pgid, task, "rank loss not observed")


def check_result(case, result, catalog):
    validators()["result"].validate(result)
    assert replay(result) == result, "replay differs"
    r = result["record"]
    assert r["case_id"] == case["id"] and r["criteria"] == case["criteria"]
    assert result["verdict"] is True and r["error"] is None
    assert set(r["criterion_results"]) == set(case["criteria"])
    assert all(v["value"] is True for v in r["criterion_results"].values())
    assert set(r["runs"]) == set(case["tasks"])
    runs = {}
    for task, definition in case["tasks"].items():
        run, = r["runs"][task]
        runs[task] = run
        op = catalog[definition["operation_id"]]
        assert run["operation_id"] == op["operation_id"] and run["task_id"] == task
        assert run["implementation"] == op["implementation"] and op["implementation"]["kind"] == "real"
        Draft202012Validator(op["input_schema"]).validate(run["arguments"])
        Draft202012Validator(op["output_schema"]).validate(run["output"])
    # Each task in these six case files is selected once. Reconstruct its
    # arguments solely from this case record so cross-case leakage is visible.
    scope = {"current": runs, "runs": r["runs"], "rounds": r["rounds"]}

    def resolve(value):
        if isinstance(value, dict):
            if value.keys() == {"ref"}:
                return lookup(value["ref"], scope)
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        return value

    for task, definition in case["tasks"].items():
        assert resolve(definition.get("arguments", {})) == runs[task]["arguments"], (case["id"], task)
    return runs


def check_controls(runs, seen):
    for name, run in runs.items():
        if run["operation_id"] != "ft.submit_scale_down":
            continue
        sent = run["output"]
        rid = sent["request_id"]
        assert rid and rid not in seen and sent["body"]["request_id"] == rid and sent["status_code"] == 202
        seen.add(rid)
        completed, = [r for r in runs.values() if r["operation_id"] == "ft.wait_topology"
                      and r["arguments"].get("request_id") == rid]
        assert completed["output"]["body"]["last_ft_request_id"] == rid, name


def check_continuous(runs):
    initial = runs["initial_schedulers"]["output"]["rows"]
    for rank in (1, 2, 3):
        assert runs[f"kill{rank}"]["output"]["pid"] == initial[rank]["pid"]
        assert runs[f"submit{rank}"]["arguments"]["removed_dp_ranks"] == [rank]
        survivors = [r for r in initial if r["dp_rank"] == 0 or r["dp_rank"] > rank]
        assert runs[f"schedulers{rank}"]["output"]["rows"] == survivors
        assert runs[f"survivor{rank}"]["output"]["body"]["meta_info"]["dp_rank"] == 0
    assert runs["last_schedulers"]["output"]["rows"] == [initial[0]]


def audit(folder):
    cases, mapping, templates, catalog = load_inputs(folder)
    command = read(folder / "command.json")
    assert command[:2] == ["reliability-benchmark", "run"] and command[2:-4] == SEQUENCE
    assert command[-4] == "--profiles" and Path(command[-3]).name == "lab-s-profiles.yaml"
    assert command[-2] == "--output-dir" and Path(command[-1]).name == "results"
    session = read(folder / "results/session.json")
    rows = session["runs"]
    assert "error" not in session and len(rows) == len(SEQUENCE)
    assert len({row["run_id"] for row in rows}) == len(rows)
    process_order, samples = process_samples(folder / "processes.jsonl")
    order = []
    request_ids = set()
    total = 0
    for i, (row, case_id) in enumerate(zip(rows, SEQUENCE)):
        case = cases[case_id]
        profile, pgid = row["engine_profile"], row["pgid"]
        assert case["engine_profile"] == profile and row["verdict"] is True
        assert Path(row["case"]).name == case_id + ".yaml" and Path(row["template"]).name == mapping[profile]
        assert row["result"] == f"{i+1:02d}-{case_id}.json"
        reuse = (i > 0 and rows[i-1]["engine_profile"] == profile and case["engine_policy"] == "require_ready"
                 and cases[SEQUENCE[i-1]]["engine_policy"] != "isolated")
        if reuse:
            assert pgid == order[-1], (i + 1, "expected target reuse")
        else:
            assert pgid not in order, (i + 1, "expected independent target")
            order.append(pgid)
        result = read(folder / "results" / row["result"])
        assert result["record"]["run_id"] == row["run_id"]
        runs = check_result(case, result, catalog)
        check_processes(pgid, templates[profile]["launch"]["argv"], samples[pgid], runs)
        check_controls(runs, request_ids)
        if case_id == CONTINUOUS:
            check_continuous(runs)
        total += len(case["criteria"])
        print(f"{i+1:02d} {case_id}: {profile} pgid={pgid} {len(case['criteria'])} criteria passed")
    assert process_order == order, "independent process groups differ from session groups"
    events = session["environment"]
    assert [(e["event"], e["pgid"]) for e in events] == [
        (event, pgid) for pgid in order for event in ("start", "ready", "release")]
    for e in events:
        row = next(r for r in rows if r["pgid"] == e["pgid"])
        assert e["template"] == row["template"] and e["engine_profile"] == row["engine_profile"]
        if e["event"] == "release":
            assert e["remaining"] == 0 and e["borrowed_container_running"] is True
    assert session["release"] == {k: v for k, v in events[-1].items() if k not in ("template", "engine_profile")}
    print(f"{len(rows)} invocations, {len(order)} released process groups, {total} criteria passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run verification without python -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    audit(parser.parse_args().directory)
