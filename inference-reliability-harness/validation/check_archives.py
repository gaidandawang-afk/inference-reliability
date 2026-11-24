"""Verify the portable lab receipts with the installed harness: python validation/check_archives.py."""
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from reliability_harness.evaluation import replay
from reliability_harness.formats import read_yaml, validators

CASES = {
    "fault-kill-pause-scale-down",
    "fault-kill-pause-double-scale-down",
    "healthy-scale-down-rejection",
    "stream-explicit-cancel",
}

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit(folder, catalog=None):
    result = read(folder / "result.json")
    validators()["result"].validate(result)
    assert replay(result) == result, folder
    record = result["record"]
    case, _ = read_yaml(folder / "case.yaml")
    assert folder.name == record["case_id"] == case["id"], folder
    assert case["criteria"] == record["criteria"], folder
    assert set(case["tasks"]) == set(record["runs"]), folder
    session = read(folder / "session.json")
    released = session["release"]
    assert released["remaining"] == 0 and released["borrowed_container_running"] is True
    assert any(x["run_id"] == record["run_id"] for x in session["runs"])
    assert read(folder / "exit.json")["exit_code"] == 0
    deployment = read(folder / "deployment.json")
    bundle = read(folder / "inputs.json")
    for label, raw_file in [(record["case_id"] + ".yaml", "case.yaml"), ("lab-s-sglang.yaml", "template.yaml")]:
        sha = hashlib.sha256((folder / raw_file).read_bytes()).hexdigest()
        assert sha == deployment["inputs"][label] == bundle[label], (folder, label)
    observations = [json.loads(line) for line in (folder / "observations.jsonl").read_text().splitlines()]
    pgid = released["pgid"]
    def pids(sample):
        return {int(parts[0]) for line in sample.get("schedulers_in_container", [])
                if (parts := line.split(None, 2))[1] == str(pgid)}
    assert any(len(pids(sample)) == 4 for sample in observations), folder
    assert not pids(observations[-1]), folder
    if catalog is None:
        return result["verdict"]
    assert result["verdict"] is True and record["error"] is None
    assert all(check["value"] is True for check in record["criterion_results"].values())
    runs = record["runs"]
    for task_id, instances in runs.items():
        assert instances, (folder, task_id)
        for invocation in instances:
            op_id = case["tasks"][task_id]["operation_id"]
            definition = catalog[op_id]
            assert invocation["operation_id"] == op_id
            assert invocation["implementation"] == definition["implementation"]
            assert invocation["implementation"]["kind"] == "real"
            Draft202012Validator(definition["input_schema"]).validate(invocation["arguments"])
            Draft202012Validator(definition["output_schema"]).validate(invocation["output"])
    def output(task):
        return runs[task][0]["output"]
    if "submit" in runs:
        sent = output("submit")
        assert sent["status_code"] == 202 and sent["request_id"] == sent["body"]["request_id"]
        completed = output("final" if "final" in runs else "decision")
        assert sent["request_id"] == completed["body"]["last_ft_request_id"]
        assert any(sample["topology"].get("last_ft_request_id") == sent["request_id"] for sample in observations)
    for task in ("kill1", "kill2"):
        if task in runs:
            actual = output(task)
            assert actual["pgid"] == pgid and actual["dp_rank"] == int(task[-1])
            assert any(actual["pid"] in pids(sample) for sample in observations)
            after = output("count_fault" + task[-1])
            assert actual["pid"] not in {row["pid"] for row in after["rows"]}
    for task in runs:
        if task.startswith("survivor"):
            rank = int(task[len("survivor"):])
            body = output(task)["body"]
            assert body["meta_info"]["dp_rank"] == rank
            assert len(body["output_ids"]) == 10
            assert body["output_ids"] in output("references")[f"dp{rank}"]["sequences"]
    if "target_abort" in runs:
        terminal = output("target_end")
        assert output("target")["rid"] == terminal["terminal_meta"]["id"]
        assert terminal["done"] and terminal["finish_type"] == "abort"
        assert output("target_active")["completion_tokens"] >= 64
        assert terminal["completion_tokens"] < 1024
        assert output("wrong_end")["completion_tokens"] == 1024
    return result["verdict"]


if __name__ == "__main__":
    root = Path(__file__).resolve().parent / "lab-s"
    batches = sorted(path for path in root.iterdir() if path.is_dir())
    assert {root / "initial", root / "final"} <= set(batches)
    for batch in batches:
        catalog = None
        if batch.name != "initial":
            definitions = read(batch / "operations.json")
            catalog = {op["operation_id"]: op for op in definitions}
            assert len(catalog) == len(definitions)
        files = sorted(batch.glob("*/result.json"))
        assert {path.parent.name for path in files} == CASES, f"incomplete {batch} archive"
        for path in files:
            actual = audit(path.parent, catalog)
            expected = not (batch.name == "initial" and path.parent.name == "stream-explicit-cancel")
            assert actual is expected, (path, actual)
            print(path.parent.relative_to(root), actual)
