"""Run the public CLI and sample independent process/HTTP observations on the lab host."""
import argparse
import datetime
import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import yaml


def command(*argv):
    return subprocess.check_output(argv, text=True, timeout=15).strip()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("template", type=Path)
    parser.add_argument("cases", type=Path, nargs="+")
    parser.add_argument("--benchmark", action="store_true", help="Use the installed Benchmark case and CLI.")
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=False, parents=True)
    launch = yaml.safe_load(args.template.read_text())["launch"]
    container = launch["container"]
    info, = json.loads(command("docker", "inspect", container))
    address = next(n["IPAddress"] for n in info["NetworkSettings"]["Networks"].values() if n["IPAddress"])
    endpoint = launch["endpoint"].replace("{container_ip}", address)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    provenance = {"started": now(), "observer_pid": os.getpid(), "host": os.uname().nodename,
                  "image_id": info["Image"], "container_id": info["Id"], "endpoint": endpoint,
                  "source_commit": command("docker", "exec", container, "git", "-C", launch["cwd"],
                                           "rev-parse", "HEAD"),
                  "inputs": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in [args.template, *args.cases]},
                  "gpus_before": command("nvidia-smi", "--query-gpu=index,memory.free,uuid",
                                         "--format=csv,noheader,nounits").splitlines()}
    (args.directory / "deployment.json").write_text(json.dumps(provenance, indent=2))
    command_line = [sys.executable, "-m", "reliability_harness", "run", "--template", str(args.template),
                    "--output-dir", str(args.directory / "results")]
    for case in args.cases:
        command_line.extend(["--case", str(case)])
    if args.benchmark:
        if len(args.cases) != 1:
            parser.error("--benchmark requires one case per independent session")
        case, = args.cases
        installed = files("reliability_benchmark").joinpath("cases", case.name)
        if installed.read_bytes() != case.read_bytes():
            raise RuntimeError(f"packaged case differs from archived input: {case}")
        command_line = [sys.executable, "-m", "reliability_benchmark", "run", case.stem,
                        "--template", str(args.template), "--output-dir", str(args.directory / "results")]
    with (args.directory / "cli.txt").open("w") as output, (args.directory / "observations.jsonl").open("w") as obs:
        process = subprocess.Popen(command_line, stdout=output, stderr=subprocess.STDOUT)
        previous = None
        while True:
            try:
                with opener.open(endpoint + "/v1/fault_tolerance/status", timeout=2) as response:
                    status = json.load(response)
            except (OSError, ValueError) as exc:
                status = {"unavailable": type(exc).__name__}
            sample = {"topology": status}
            try:
                rows = command("docker", "exec", container, "ps", "-eo", "pid=,pgid=,args=")
                sample["schedulers_in_container"] = [
                    line.strip() for line in rows.splitlines() if len(line.split(None, 2)) == 3
                    and line.split(None, 2)[2].startswith("sglang::scheduler")]
            except (OSError, subprocess.SubprocessError) as exc:
                sample["process_observation_error"] = str(exc)
            if sample != previous:
                print(json.dumps({"at": now(), **sample}), file=obs, flush=True)
                previous = sample
            if process.poll() is not None:
                break
            time.sleep(0.35)
    (args.directory / "exit.json").write_text(json.dumps({"at": now(), "exit_code": process.returncode}))
    return process.returncode


if __name__ == "__main__":
    raise SystemExit(main())
