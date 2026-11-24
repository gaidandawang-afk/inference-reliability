"""Run the transferred tests and GPU checks using the installed wheels."""
from importlib import metadata
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

root = Path(__file__).resolve().parent
report = {"python": sys.version, "platform": platform.platform(), "packages": {
    name: metadata.version(name) for name in
    ("inference-reliability-harness", "inference-reliability-benchmark", "PyYAML", "jsonschema", "httpx", "jq")}}
status = {"stage": "tests", "started_at": time.time(), "tests": {}, "gpu": {}}


def save():
    (root / "status.json").write_text(json.dumps(status, indent=2))


try:
    (root / "environment.json").write_text(json.dumps(report, indent=2))
    for name in ("harness", "benchmark"):
        command = [sys.executable, "-m", "unittest", "discover", "-s",
                   str(root / f"inference-reliability-{name}" / "tests"), "-v"]
        save()
        with (root / f"unittest-{name}.log").open("w") as sink:
            completed = subprocess.run(command, cwd=root, stdout=sink, stderr=subprocess.STDOUT)
        status["tests"][name] = {"command": command, "exit_code": completed.returncode}
        save()
        assert completed.returncode == 0, name
    status["stage"] = "gpu"
    save()
    jobs = {}
    script = root / "inference-reliability-benchmark/validation/declared-scoring/run_gpu.py"
    for engine in ("sglang", "vllm"):
        command = [sys.executable, str(script), "--engine", engine, "--output-dir", str(root / engine)]
        with (root / f"driver-{engine}.log").open("w") as sink:
            jobs[engine] = subprocess.Popen(command, cwd=root, stdout=sink, stderr=subprocess.STDOUT)
        status["gpu"][engine] = {"command": command, "pid": jobs[engine].pid}
    save()
    while jobs:
        for engine, job in list(jobs.items()):
            code = job.poll()
            if code is not None:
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
    status["updated_at"] = time.time()
    save()
