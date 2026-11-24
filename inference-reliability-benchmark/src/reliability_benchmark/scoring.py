"""Validate case-owned scoring declarations and score archived observations."""
from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft202012Validator


@lru_cache(maxsize=1)
def _validator():
    root = Path(__file__).resolve().parent
    path = root / "scoring.schema.json"
    if not path.is_file():
        path = root.parents[1] / "doc" / "scoring.schema.json"
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def scored_criteria(case):
    """Return selected criteria, or None for a single overall-verdict point."""
    metadata = case.get("metadata", {})
    if "scoring" not in metadata:
        return None
    declaration = metadata["scoring"]
    _validator().validate(declaration)
    selected = declaration["criteria"]
    for name in selected:
        if name not in (case.get("criteria") or {}):
            raise ValueError(f"metadata.scoring.criteria: unknown criterion {name!r}")
    return selected


def score(session, directory):
    """Only True earns one point; declared missing observations remain in the total."""
    values, items = [], []
    for row in session["runs"]:
        result = json.loads((Path(directory) / row["result"]).read_text(encoding="utf-8"))
        record = result["record"]
        selected = scored_criteria(record)
        if selected is None:
            values.append(result["verdict"])
            continue
        criteria = record.get("criterion_results", {})
        for name in selected:
            value = criteria.get(name, {}).get("value")
            values.append(value)
            items.append({"case": record["case_id"], "criterion": name,
                          "value": value, "points": int(value is True)})
    passed = sum(value is True for value in values)
    summary = {"total": len(values), "passed": passed, "failed": sum(value is False for value in values),
               "undetermined": sum(value is None for value in values), "score": passed / len(values)}
    if items:
        summary["items"] = items
    return summary
