"""Temporary CPU quota changes for the dedicated vLLM calibration container."""
from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import time


CONTAINER = "reliability-vllm-load-20261122"
FIELDS = ("NanoCpus", "CpuQuota", "CpuPeriod")


class QuotaGuard:
    def __init__(self, container, archive):
        if container != CONTAINER:
            raise ValueError("quota experiment is restricted to " + CONTAINER)
        self.container, self.archive = container, Path(archive)
        self.original = self.snapshot()
        self.container = self.original["container_id"]
        cfg = self.original["host_config"]
        if cfg["NanoCpus"] > 0 and cfg["CpuQuota"] == cfg["CpuPeriod"] == 0:
            self.mode = "nanocpus"
        elif cfg["NanoCpus"] == 0 and cfg["CpuQuota"] > 0 and cfg["CpuPeriod"] > 0:
            self.mode = "quota_period"
        else:
            raise ValueError("expected an existing finite CPU quota in one unambiguous Docker representation")
        self.record = {"original": self.original, "mode": self.mode, "phases": []}
        self.save()

    def snapshot(self):
        obj, = json.loads(subprocess.check_output(["docker", "inspect", self.container], text=True))
        if obj["Name"] != "/" + CONTAINER or not obj["State"]["Running"]:
            raise RuntimeError("dedicated calibration container identity/state changed")
        pid = obj["State"]["Pid"]
        group = next(line[3:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
                     if line.startswith("0::"))
        cpu_max_path = Path("/sys/fs/cgroup") / group.lstrip("/") / "cpu.max"
        return {"monotonic_seconds": time.monotonic(), "container_id": obj["Id"],
                "container_name": obj["Name"], "host_config": {k: obj["HostConfig"][k] for k in FIELDS},
                "cpu_max_path": str(cpu_max_path), "cpu_max": cpu_max_path.read_text().strip()}

    def save(self):
        self.archive.write_text(json.dumps(self.record, indent=2), encoding="utf-8")

    def update(self, cores=None):
        cfg = self.original["host_config"]
        if self.mode == "nanocpus":
            amount = Decimal(cfg["NanoCpus"]) / Decimal(10**9) if cores is None else Decimal(str(cores))
            options = ["--cpus", format(amount, "f")]
        else:
            quota = cfg["CpuQuota"] if cores is None else int(Decimal(str(cores)) * cfg["CpuPeriod"])
            options = ["--cpu-period", str(cfg["CpuPeriod"]), "--cpu-quota", str(quota)]
        subprocess.run(["docker", "update", *options, self.container], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def restore(self):
        before = self.snapshot()
        if before["host_config"] != self.original["host_config"] or before["cpu_max"] != self.original["cpu_max"]:
            self.update()
        after = self.snapshot()
        restored = (after["host_config"] == self.original["host_config"] and
                    after["cpu_max"] == self.original["cpu_max"])
        result = {"restored": restored, "before": before, "after": after}
        self.record["last_restore"] = result
        self.save()
        if not restored:
            raise RuntimeError("CPU quota restoration did not match initial Docker config and cpu.max")
        return result

    @contextmanager
    def phase(self, name, cores):
        if not isinstance(cores, (int, float)) or isinstance(cores, bool) or not 0 < cores < float("inf"):
            raise ValueError("cpu_quota_cores must be finite and positive")
        entry = {"phase": name, "requested_cores": cores, "before": self.snapshot()}
        if entry["before"]["host_config"] != self.original["host_config"]:
            raise RuntimeError("CPU config changed outside this quota experiment")
        self.record["phases"].append(entry)
        self.save()
        try:
            self.update(cores)
            entry["applied"] = self.snapshot()
            quota, period = entry["applied"]["cpu_max"].split()
            if quota == "max" or abs(float(quota) / float(period) - cores) > 1 / float(period):
                raise RuntimeError("effective cpu.max does not match requested quota")
            self.save()
            yield entry
        except BaseException as exc:
            entry["error"] = {"type": type(exc).__name__, "message": str(exc)}
            raise
        finally:
            try:
                entry["restore"] = self.restore()
            finally:
                self.save()
