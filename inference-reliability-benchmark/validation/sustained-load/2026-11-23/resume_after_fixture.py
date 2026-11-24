"""Re-run the failed C3 tests after transferring their missing archive, then run GPU checks."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time

root = Path(__file__).resolve().parent
status = json.loads((root / "status.json").read_text())
assert status["stage"] == "failed" and status["error"] == "AssertionError: benchmark"
(root / "initial-status.json").write_text(json.dumps(status, indent=2))
original_log = (root / "unittest-benchmark.log").read_text()
assert original_log.count("FileNotFoundError:") == 4 and "FAILED (errors=4)" in original_log
assert all("validation/c3-stream/controlled/records.zip" in line
           for line in original_log.splitlines() if line.startswith("FileNotFoundError:"))
manifest = json.loads((root / "input-manifest.json").read_text())
assert all(sha256((root / name).read_bytes()).hexdigest() == digest for name, digest in manifest.items())


def save():
    status["updated_at"] = time.time()
    (root / "status.json").write_text(json.dumps(status, indent=2))


try:
    command = [sys.executable, "-m", "unittest", "discover", "-s",
               str(root / "inference-reliability-benchmark/tests"), "-p", "test_c3_stream_cases.py", "-v"]
    with (root / "unittest-benchmark-repair.log").open("w") as sink:
        code = subprocess.run(command, cwd=root, stdout=sink, stderr=subprocess.STDOUT).returncode
    status["tests"]["benchmark"]["fixture_repair"] = {
        "cause": "test input bundle omitted validation/c3-stream/controlled/records.zip",
        "fixture_sha256": manifest["inference-reliability-benchmark/validation/c3-stream/controlled/records.zip"],
        "command": command, "exit_code": code}
    save()
    assert code == 0
    status.pop("error")
    status["stage"] = "gpu"
    jobs = {}
    script = root / "inference-reliability-benchmark/validation/declared-scoring/run_gpu.py"
    for engine in ("sglang", "vllm"):
        command = [sys.executable, str(script), "--engine", engine, "--output-dir", str(root / engine),
                   "--resource-dir", "/tmp/reliability-load-20261123"]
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
