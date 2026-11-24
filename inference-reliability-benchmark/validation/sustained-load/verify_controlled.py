"""Export the source-tree fixture and raw-observation counterexamples for review."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from reliability_benchmark.scoring import score, scored_criteria
from reliability_harness.evaluation import evaluate, replay
from reliability_harness.formats import validators

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from test_sustained_load import CASE, controlled, counterexample, recalculate


def replace_observations(record, replacements):
    """Keep the same synthetic observation consistent in runs, rounds and arguments."""
    by_keys = {}
    for old, new in replacements:
        by_keys.setdefault(frozenset(old), []).append((old, new))

    def visit(value):
        if isinstance(value, dict):
            for old, new in by_keys.get(frozenset(value), []):
                if value == old:
                    return deepcopy(new)
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        return value

    return visit(record)


def synchronize_raw_outputs(original, changed):
    replacements = []
    for task, runs in original["runs"].items():
        for index, run in enumerate(runs):
            before, after = run.get("output"), changed["runs"][task][index].get("output")
            if before != after:
                replacements.append((before, after))
    return replace_observations(original, replacements)


def archived_score(result, directory):
    path = directory / "result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return score({"runs": [{"result": path.name}]}, directory)


async def main(output):
    output.mkdir(parents=True, exist_ok=False)
    plan, original, bindings = await controlled()
    assert original["error"] is None
    assert evaluate(plan["criteria"], original) is True
    selected = scored_criteria(plan)
    cases = []
    with TemporaryDirectory() as temporary, ZipFile(output / "records.zip", "w", ZIP_DEFLATED) as archive:
        for name in ("positive", *selected, "timeout", "restart", "missing"):
            if name == "positive":
                record, description = deepcopy(original), "unaltered controlled Plan execution"
            else:
                record, description = counterexample(name, original)
                record = synchronize_raw_outputs(original, record)
                for index, checkpoint in enumerate(record["runs"]["checkpoint"]):
                    checkpoint["output"] = await bindings["kernel.transform"].handler(checkpoint["arguments"], None)
                    record["rounds"]["checkpoint"][index] = checkpoint["output"]
                await recalculate(plan, record, bindings)
            result = {"record": record, "verdict": evaluate(plan["criteria"], record)}
            validators()["result"].validate(result)
            values = {key: item["value"] for key, item in record["criterion_results"].items()}
            summary = archived_score(result, Path(temporary))
            points = summary["passed"]
            assert summary["total"] == len(selected) == 18
            if name == "positive":
                assert points == 18
            elif name in selected:
                assert values[name] is False
                assert next(item["points"] for item in summary["items"] if item["criterion"] == name) == 0
                assert points == 17, (name, values)
            elif name == "timeout":
                assert all(values[key] is False for key in ("ttft", "latency", "delivery"))
            elif name == "restart":
                assert points == 0 and all(value is False for value in values.values())
            else:
                assert values["device_memory"] is None and points == 17
            assert replay(result)["record"]["criterion_results"] == record["criterion_results"]
            archive.writestr(f"{name}.json", json.dumps(result, ensure_ascii=False, indent=2))
            cases.append({"scenario": name, "description": description, "record": f"records.zip!/{name}.json",
                          "verdict": result["verdict"], "points": points, "total": 18,
                          "criteria": values, "score": summary})
    (output / "verification.json").write_text(json.dumps({
        "kind": "controlled observations from source-tree test fixture; not GPU or elapsed-wall-time evidence",
        "case": CASE, "scenarios": cases,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "scenarios": len(cases), "positive_points": cases[0]["points"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    asyncio.run(main(parser.parse_args().output_dir))
