"""Independently observe SGLang processes while the installed Benchmark runs a sequence."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time


def observe(container, port):
    listing = subprocess.check_output(["docker", "exec", container, "ps", "-eo", "pid=,pgid=,args="],
                                      text=True, timeout=10)
    groups = {}
    ranks = []
    for line in listing.splitlines():
        pid, pgid, command = line.strip().split(None, 2)
        args = command.split()
        if (pid == pgid and "sglang.launch_server" in args and "--port" in args
                and args[args.index("--port") + 1] == str(port)):
            groups[pgid] = {"ft": "--enable-fault-tolerance" in args,
                            "redundant_experts": int(args[args.index("--ep-num-redundant-experts") + 1]),
                            "mem_fraction_static": float(args[args.index("--mem-fraction-static") + 1]),
                            "schedulers": {}}
        match = re.match(r"sglang::scheduler_DP(\d+)(?:_|$)", command)
        if match:
            ranks.append((pgid, match[1], int(pid)))
    for pgid, rank, pid in ranks:
        if pgid in groups:
            groups[pgid]["schedulers"][rank] = pid
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--profiles", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    args.output_dir.mkdir(exist_ok=False, parents=True)
    cmd = ["reliability-benchmark", "run", *args.cases, "--profiles", args.profiles,
           "--output-dir", str(args.output_dir / "results")]
    (args.output_dir / "command.json").write_text(json.dumps(cmd, indent=2) + "\n")
    with (args.output_dir / "processes.jsonl").open("x") as samples:
        with subprocess.Popen(cmd) as job:
            previous = None
            while True:
                groups = observe(args.container, args.port)
                if groups != previous:
                    at = datetime.now(timezone.utc).isoformat()
                    print(json.dumps({"at": at, "groups": groups}), file=samples, flush=True)
                    previous = groups
                if job.poll() is not None:
                    return job.returncode
                time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
