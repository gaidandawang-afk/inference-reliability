"""Export controlled Plan executions and minimal altered-observation counterexamples."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

from reliability_harness.evaluation import evaluate, replay
from reliability_harness.formats import validators

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from test_pressure_soak_cases import IDS, controlled


def replace_observation(value, old, new):
    if value == old:
        return deepcopy(new)
    if isinstance(value, dict):
        return {key: replace_observation(item, old, new) for key, item in value.items()}
    if isinstance(value, list):
        return [replace_observation(item, old, new) for item in value]
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    out = parser.parse_args().output_dir
    out.mkdir(parents=True, exist_ok=False)
    summary = []
    with ZipFile(out / "records.zip", "w", ZIP_DEFLATED) as archive:
        for case in IDS:
            plan, record = asyncio.run(controlled(case))
            old = record["runs"]["profile"][0]["output"]
            new = {**old, "fds": old["fds"] + 17,
                   "processes": [{**p, "fds": p["fds"] + 17} for p in old["processes"]]}
            decisive = "resource_budget"
            change = "intermediate FD count exceeds baseline by 17; final count recovers"
            negative = replace_observation(record, old, new)
            for scenario, sample, expected in (("positive", record, True), ("negative", negative, False)):
                result = {"record": sample, "verdict": evaluate(plan["criteria"], sample)}
                validators()["result"].validate(result)
                assert result["verdict"] is expected
                assert replay(result)["record"]["criterion_results"] == sample["criterion_results"]
                archive.writestr(f"{case}/{scenario}.json", json.dumps(result, indent=2))
            summary.append({"case": case, "positive": True, "negative": False,
                            "negative_criterion": decisive, "changed_observation": change})
    (out / "verification.json").write_text(json.dumps({
        "kind": "controlled observations; mock clock advances 60 seconds per call",
        "cases": summary}, indent=2))


if __name__ == "__main__":
    main()
