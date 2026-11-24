"""Submit packaged or authored cases to the Harness in the requested order."""
import argparse
from contextlib import ExitStack
from importlib.resources import as_file, files
import json
from pathlib import Path
import sys

from jsonschema import ValidationError

from .scoring import score, scored_criteria


def cases():
    return {
        path.name.removesuffix(".yaml"): path
        for path in files("reliability_benchmark").joinpath("cases").iterdir()
        if path.is_file() and path.name.endswith(".yaml")
    }


def main(argv=None):
    catalog = cases()
    parser = argparse.ArgumentParser(prog="reliability-benchmark")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list the packaged case IDs")
    show = commands.add_parser("show", help="print a complete case YAML")
    show.add_argument("case", choices=sorted(catalog))
    run = commands.add_parser("run", help="run packaged case IDs or YAML paths in order")
    check = commands.add_parser("validate", help="validate scoring and compile case IDs or YAML paths")
    for command, nargs in ((run, "*"), (check, "+")):
        command.add_argument("case", nargs=nargs, metavar="CASE", help="packaged ID or YAML path; run defaults to all IDs")
        command.add_argument("--template", help="deployment template selecting the operation adapter")
    run.add_argument("--output-dir", required=True, help="new directory for the result and session evidence")
    args = parser.parse_args(argv)
    if args.command == "list":
        print("\n".join(sorted(catalog)))
        return 0
    if args.command == "show":
        print(catalog[args.case].read_text(encoding="utf-8"), end="")
        return 0
    from reliability_harness.cli import main as run_harness, save_json
    from reliability_harness.formats import DocumentError, diagnostic, read_yaml, validators

    requested = args.case or sorted(catalog)
    with ExitStack() as stack:
        paths = []
        for item in requested:
            path = stack.enter_context(as_file(catalog[item])) if item in catalog else Path(item)
            if not path.is_file():
                parser.error(f"unknown case ID or YAML path {item!r}; see 'reliability-benchmark list'")
            paths.append(path)
        try:
            for path in paths:
                case, _ = read_yaml(path)
                validators()["case"].validate(case)
                try:
                    scored_criteria(case)
                except (ValueError, ValidationError) as exc:
                    raise DocumentError(f"{path} /metadata/scoring: {diagnostic(exc)}") from exc
        except (ValueError, OSError, ValidationError) as exc:
            print(diagnostic(exc), file=sys.stderr)
            return 1
        options = [args.command]
        if args.template is not None:
            options.extend(["--template", args.template])
        if args.command == "validate":
            return run_harness([*options, *map(str, paths)])
        options.extend(["--output-dir", args.output_dir])
        for path in paths:
            options.extend(["--case", str(path)])
        status = run_harness(options)
    if status:
        return status

    directory = Path(args.output_dir)
    session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    verdicts = [row["verdict"] for row in session["runs"]]
    if len(verdicts) != len(requested) or session.get("error"):
        raise RuntimeError("incomplete harness session")
    summary = score(session, directory)
    save_json(directory / "score.json", summary)
    print(json.dumps(summary))
    return 0
