import argparse
import json
import math
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4

from jsonschema import ValidationError

from . import Harness
from .api import default_registry
from .batch import prepare_cases
from .environment import Environment
from .evaluation import replay
from .formats import diagnostic, validators
from .planning import build


def _archive_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"non-finite number in archive: {text}")
    return value


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"output already exists: {path}")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(value, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _run(args):
    if args.output and len(args.case) != 1:
        raise ValueError("--output requires exactly one case")
    if args.output and Path(args.output).exists():
        raise FileExistsError(args.output)
    dest = Path(args.output_dir) if args.output_dir else None
    if dest:
        dest.mkdir(parents=True, exist_ok=False)
    summary = {"runs": [], "release": None, "environment": []}
    env = None
    session = None
    try:
        env = Environment.from_file(args.template)
        summary["deployment"] = env.deployment
        registry = default_registry(operation_adapter=env.operation_adapter)
        cases = prepare_cases(args.case, registry)
        session = Harness(env, registry)
        with session:
            for case in cases:
                result = session._run_plan(case.plan, case.bindings, str(uuid4()))
                validators()["result"].validate(result)
                name = f"{len(summary['runs']) + 1:02d}-{case.path.stem}.json"
                save_json(dest / name if dest else args.output, result)
                record = result["record"]
                prepared = record["error"] is None or record["error"]["stage"] == "execution"
                row = {"case": str(case.path), "result": name if dest else str(args.output),
                       "pgid": env.target.pgid if prepared else None,
                       "run_id": record["run_id"], "verdict": result["verdict"]}
                summary["runs"].append(row)
                print(json.dumps(row), flush=True)
    except Exception as exc:
        summary["error"] = diagnostic(exc)
        raise
    finally:
        if dest:
            if env is not None:
                summary["environment"] = env.observations
            if session is not None:
                summary["release"] = session.release_result
            save_json(dest / "session.json", summary)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="reliability-harness")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="Run one or more cases in a Linux target session.")
    run.add_argument("--template", help="Deployment YAML for this sequence (default: bundled local SGLang template).")
    run.add_argument("--case", action="append", required=True)
    dest = run.add_mutually_exclusive_group(required=True)
    dest.add_argument("--output")
    dest.add_argument("--output-dir")
    check = sub.add_parser("validate", help="Compile a case without contacting a target.")
    check.add_argument("case", nargs="+")
    catalog = sub.add_parser("operations", help="List operation signatures and their completion conditions.")
    for command in (check, catalog):
        command.add_argument("--template", help="Select the operation adapter from this deployment template.")
    rejudge = sub.add_parser("replay", help="Re-evaluate a saved result without a target.")
    rejudge.add_argument("result")
    rejudge.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "run":
            return _run(args)
        if args.cmd == "replay":
            original = json.loads(Path(args.result).read_text(encoding="utf-8"),
                                  parse_constant=_archive_number, parse_float=_archive_number)
            if isinstance(original, dict) and isinstance(original.get("record"), dict):
                version = original["record"].get("record_version")
                if type(version) is not int or version != 1:
                    raise ValueError(f"unsupported record_version {version!r}")
            validators()["result"].validate(original)
            new = replay(original)
            validators()["result"].validate(new)
            if args.output:
                save_json(args.output, new)
            else:
                print(json.dumps(new, ensure_ascii=False))
        else:
            env = Environment.from_file(args.template)
            registry = default_registry(operation_adapter=env.operation_adapter)
            if args.cmd == "operations":
                print(json.dumps(registry.definitions(), indent=2, ensure_ascii=False))
            else:
                for file in args.case:
                    plan, bindings = build(file, registry)
                    print(f"{plan['id']}: {len(plan['tasks'])} tasks, {len(bindings)} operations")
    except (ValueError, OSError, RuntimeError, ValidationError) as exc:
        print(diagnostic(exc), file=sys.stderr)
        return 1
    return 0
