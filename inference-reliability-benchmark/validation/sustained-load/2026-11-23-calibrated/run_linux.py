"""Validate installed wheels, then run ordinary and multi-score GPU cases."""
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import platform
import subprocess
import sys
import time
from zipfile import ZipFile

root = Path(__file__).resolve().parent
status = {"stage": "verify-installation", "tests": {}, "gpu": {}, "started_at": time.time()}


def save():
    status["updated_at"] = time.time()
    (root / "status.json").write_text(json.dumps(status, indent=2))


def run_log(name, command):
    save()
    with (root / name).open("w") as sink:
        result = subprocess.run(command, cwd=root, stdout=sink, stderr=subprocess.STDOUT)
    return result.returncode


try:
    manifest = json.loads((root / "input-manifest.json").read_text())
    assert all(sha256((root / name).read_bytes()).hexdigest() == digest for name, digest in manifest.items())
    installed = []
    for name in ("harness", "benchmark"):
        dist = metadata.distribution(f"inference-reliability-{name}")
        wheel, = (root / "wheels").glob(f"inference_reliability_{name}-*.whl")
        with ZipFile(wheel) as archive:
            members = [p for p in archive.namelist() if p.startswith(f"reliability_{name}/") and not p.endswith("/")]
            for member in members:
                assert dist.locate_file(member).read_bytes() == archive.read(member), member
        installed.append({"package": dist.metadata["Name"], "version": dist.version,
                          "wheel_sha256": sha256(wheel.read_bytes()).hexdigest(), "matched_files": len(members)})
    (root / "installed-files.json").write_text(json.dumps(installed, indent=2))
    (root / "environment.json").write_text(json.dumps({"python": sys.version, "platform": platform.platform(),
        "packages": {d.metadata["Name"]: d.version for d in metadata.distributions()}}, indent=2))
    status["stage"] = "tests"
    for name in ("harness", "benchmark"):
        command = [sys.executable, "-m", "unittest", "discover", "-s",
                   str(root / f"inference-reliability-{name}/tests"), "-v"]
        code = run_log(f"unittest-{name}.log", command)
        status["tests"][name] = {"command": command, "exit_code": code}
        save()
        assert code == 0, name
    status["stage"] = "gpu"
    for container in ("sglang-ssh-nightly-cu13-20261010", "reliability-vllm-load-20261122"):
        processes = subprocess.check_output(["docker", "top", container, "-eo", "pid,pgid,comm"], text=True)
        assert len(processes.strip().splitlines()) == 2, processes
        subprocess.run(["docker", "exec", container, "mkdir", "-p", "/tmp/reliability-calibrated-20261123"], check=True)
    jobs = {}
    script = root / "inference-reliability-benchmark/validation/declared-scoring/run_gpu.py"
    for engine in ("sglang", "vllm"):
        command = [sys.executable, str(script), "--engine", engine, "--output-dir", str(root / engine),
                   "--resource-dir", "/tmp/reliability-calibrated-20261123"]
        with (root / f"driver-{engine}.log").open("w") as sink:
            jobs[engine] = subprocess.Popen(command, cwd=root, stdout=sink, stderr=subprocess.STDOUT)
        status["gpu"][engine] = {"command": command, "pid": jobs[engine].pid}
    save()
    while jobs:
        for engine, job in list(jobs.items()):
            if (code := job.poll()) is not None:
                status["gpu"][engine]["exit_code"] = code
                del jobs[engine]
                save()
        if jobs:
            time.sleep(5)
    assert all(item["exit_code"] == 0 for item in status["gpu"].values())
    status["stage"] = "complete"
except Exception as exc:
    status.update(stage="failed", error=f"{type(exc).__name__}: {exc}")
    raise
finally:
    save()
