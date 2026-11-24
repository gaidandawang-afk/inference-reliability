"""Compile the submitted cases in order before starting the suite's environment."""
from dataclasses import dataclass
from pathlib import Path

from .planning import build


@dataclass
class PreparedCase:
    path: Path
    plan: dict
    bindings: dict


def prepare_cases(case_paths, registry):
    cases = []
    for path in case_paths:
        plan, bindings = build(path, registry)
        cases.append(PreparedCase(Path(path), plan, bindings))
    return cases
