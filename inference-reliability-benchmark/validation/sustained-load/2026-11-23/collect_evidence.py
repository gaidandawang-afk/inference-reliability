"""Collect this run's structured state and result files without reading engine logs."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parent
release = {"gpus": subprocess.check_output([
    "nvidia-smi", "--query-gpu=index,uuid,memory.used", "--format=csv,noheader"], text=True), "containers": {}}
for container in ("sglang-ssh-nightly-cu13-20261010", "reliability-vllm-load-20261122"):
    release["containers"][container] = {
        "processes": subprocess.check_output(["docker", "top", container, "-eo", "pid,pgid,comm"], text=True),
        "clock_cpu": subprocess.check_output(["docker", "exec", container, "cat", "/proc/self/timens_offsets",
             "/sys/fs/cgroup/cpu.max", "/sys/fs/cgroup/cpuset.cpus.effective"], text=True)}
(root / "release-check.json").write_text(json.dumps(release, indent=2))
paths = []
for path in root.rglob("*"):
    relative = path.relative_to(root)
    if not path.is_file() or relative.parts[0] in {"venv", "inference-reliability-harness", "inference-reliability-benchmark"}:
        continue
    if path.name in {"evidence.zip", "evidence-manifest.json"} or "__pycache__" in relative.parts:
        continue
    paths.append(path)
manifest = {path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest() for path in paths}
(root / "evidence-manifest.json").write_text(json.dumps(manifest, indent=2))
with ZipFile(root / "evidence.zip", "w", ZIP_DEFLATED) as archive:
    for path in paths + [root / "evidence-manifest.json"]:
        archive.write(path, path.relative_to(root).as_posix())
print(json.dumps({"files": len(paths), "bytes": (root / "evidence.zip").stat().st_size, "release": release}))
