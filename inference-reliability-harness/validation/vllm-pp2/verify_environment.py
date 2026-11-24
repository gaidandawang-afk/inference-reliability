"""Exercise both source trees on one borrowed container. Run on the Docker host."""
import argparse
import json
from importlib.resources import files
from pathlib import Path

import yaml
from reliability_harness.cli import main as harness_cli


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--devices", help="Site allocation override, shared by both commits")
    args = parser.parse_args()
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=False)
    deploy = Path(__file__).resolve().parent
    template = yaml.safe_load(files("reliability_harness").joinpath("templates/vllm/airr20/pp2.yaml").read_text())
    if args.devices:
        template["launch"]["env"]["CUDA_VISIBLE_DEVICES"] = args.devices
    smoke = deploy / "smoke.yaml"
    case = yaml.safe_load(smoke.read_text(encoding="utf-8"))
    case["engine_policy"] = "restart"
    restart = out / "smoke-restart.yaml"
    restart.write_text(yaml.safe_dump(case, sort_keys=False), encoding="utf-8")

    containers = set()
    commits = {"before": "7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a",
               "after": "3f8d42c81fe8d3842a9e05c9f5d98290b7f79736"}
    for side, commit in commits.items():
        template["launch"]["git_commit"] = commit
        selected = out / f"{side}.yaml"
        selected.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
        dest = out / side
        status = harness_cli(["run", "--template", str(selected),
                              "--case", str(smoke), "--case", str(restart),
                              "--output-dir", str(dest)])
        if status:
            raise SystemExit(status)
        session = json.loads((dest / "session.json").read_text(encoding="utf-8"))
        runs, events = session["runs"], session["environment"]
        if len(runs) != 2 or not all(run["verdict"] is True for run in runs):
            raise SystemExit(f"{side}: inference failed; see {dest}")
        if [e["event"] for e in events] != ["start", "ready", "release"] * 2:
            raise SystemExit(f"{side}: unexpected lifecycle; see {dest}")
        if runs[0]["pgid"] == runs[1]["pgid"]:
            raise SystemExit(f"{side}: restart reused the first process group")
        for run, start, ready, release in zip(runs, events[::3], events[1::3], events[2::3]):
            if not (run["pgid"] == start["pgid"] == ready["pgid"] == release["pgid"]
                    and start["git_commit"] == commit
                    and start["container"] == release["container"]
                    and release["remaining"] == 0 and release["borrowed_container_running"] is True):
                raise SystemExit(f"{side}: process group or container mismatch; see {dest}")
            containers.add(start["container"])
        print(f"{side}: inference, restart and release passed", flush=True)
    if len(containers) != 1:
        raise SystemExit("before and after ran in different containers")


if __name__ == "__main__":
    main()
