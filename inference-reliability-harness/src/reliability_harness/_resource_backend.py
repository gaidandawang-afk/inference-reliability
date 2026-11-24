"""Linux resource controls for an explicitly exclusive managed target."""
import json
import math
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

from .environment import _command


_CGROUP_WRITE = r'''
import json, os, sys
from pathlib import Path
values = json.loads(sys.argv[1])
if not values or set(values) - {"cpu.max", "memory.high"}:
    raise ValueError("unsupported cgroup control")
for name, value in values.items():
    fd = os.open(str(Path("/control") / name), os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, (value + "\n").encode())
    finally:
        os.close(fd)
print(json.dumps({name: (Path("/control") / name).read_text().strip() for name in values}))
'''

_NETWORK = r'''
import json, pathlib, subprocess, sys
args = json.loads(sys.argv[1])
interface = args["interface"]
if not interface or "/" in interface or len(interface) > 15:
    raise ValueError("invalid interface")
def command(*argv):
    return subprocess.check_output(list(argv), text=True)
if args["action"] == "apply":
    command("tc", "qdisc", "add", "dev", interface, "root", "handle", args["handle"],
            "tbf", "rate", str(args["value"]) + "bit", "burst", "4096", "limit", "262144")
elif args["action"] == "restore":
    current = json.loads(command("tc", "-j", "-s", "qdisc", "show", "dev", interface))
    root = [row for row in current if row.get("root")]
    if any(row.get("handle") == args["handle"] and row.get("kind") == "tbf" for row in root):
        command("tc", "qdisc", "del", "dev", interface, "root", "handle", args["handle"])
    elif any(row.get("kind") != "noqueue" for row in root):
        raise RuntimeError("network root changed outside this resource handle")
rows = json.loads(command("tc", "-j", "-s", "qdisc", "show", "dev", interface))
stats = pathlib.Path("/sys/class/net") / interface / "statistics"
print(json.dumps({"qdiscs": rows, "tx_bytes": int((stats / "tx_bytes").read_text()),
                  "netns": pathlib.Path("/proc/self/ns/net").readlink().as_posix()}))
'''


def _numbers(path):
    return {parts[0]: int(parts[1]) for line in path.read_text().splitlines()
            if len(parts := line.split()) == 2}


def _pressure(path):
    result = {}
    if path.exists():
        for line in path.read_text().splitlines():
            row = line.split()
            values = dict(part.split("=", 1) for part in row[1:])
            result[row[0]] = int(values["total"]) / 1_000_000
    return result


class ResourceController:
    def __init__(self, target, selector):
        self.target = target
        self.selector = dict(selector)
        self.resource = selector["resource"]
        self.info = None
        self.identity = None
        self.cgroup = None
        self.mutation_started = False
        self.network_handle = f"{int(uuid4().hex[:4], 16) or 1:x}:"

    async def _resolve(self, require_alive=False):
        if self.target.pgid is None or not self.selector.get("exclusive"):
            raise ValueError("resource control requires an exclusive managed target")
        if self.target.container:
            info, = json.loads(await _command(["docker", "inspect", self.target.container]))
            if not info["State"]["Running"]:
                raise RuntimeError("target container is not running")
            identity = (info["Id"], info["State"]["Pid"], info["State"]["StartedAt"])
            if self.identity is not None and identity != self.identity:
                raise RuntimeError("target container identity changed")
            self.info, self.identity = info, identity
            pid = identity[1]
        else:
            pid = self.target.pgid
        if self.resource in ("cpu", "memory_high"):
            try:
                membership = Path(f"/proc/{pid}/cgroup").read_text()
            except FileNotFoundError:
                if self.target.container or self.cgroup is None or require_alive:
                    raise
                # A service exit must not strand a limit on its surviving cgroup.
                # Keep the original scope; never discover a replacement process.
                return
            relative = next((line[3:] for line in membership.splitlines()
                             if line.startswith("0::")), None)
            if not relative or relative == "/":
                raise ValueError("a dedicated cgroup v2 is required; root cgroup is not a target")
            root = Path("/sys/fs/cgroup").resolve()
            cgroup = (root / relative.lstrip("/")).resolve()
            if not cgroup.is_relative_to(root) or (self.cgroup is not None and self.cgroup != cgroup):
                raise RuntimeError("target cgroup identity changed")
            self.cgroup = cgroup
        if self.resource == "network_rate":
            mode = self.info["HostConfig"]["NetworkMode"] if self.info else "host"
            if not self.target.container or mode == "host" or mode.startswith("container:"):
                raise ValueError("network control requires a container with a private network namespace")

    async def _python(self, source, args, privileged=False):
        if self.target.container:
            argv = ["docker", "exec", "-i"]
            if privileged:
                argv.append("--privileged")
            argv += [self.info["Id"], "python3"]
        else:
            argv = [sys.executable]
        return json.loads(await _command([*argv, "-", json.dumps(args)], source.encode()))

    async def _gpu_command(self, *args):
        argv = (["docker", "exec", "--privileged", self.info["Id"]]
                if self.target.container else [])
        return (await _command([*argv, "nvidia-smi", *args])).decode().strip()

    async def _write_cgroup(self, values):
        if all(os.access(self.cgroup / name, os.W_OK) for name in values):
            for name, value in values.items():
                fd = os.open(self.cgroup / name, os.O_WRONLY | os.O_NONBLOCK)
                try:
                    os.write(fd, (value + "\n").encode())
                finally:
                    os.close(fd)
        elif self.info is not None:
            # The daemon grants access only to the resolved target subtree. The
            # short-lived writer runs in its own cgroup, outside the applied limit.
            await _command([
                "docker", "run", "--rm", "-i", "--runtime", "runc", "--network", "none",
                "-e", "NVIDIA_VISIBLE_DEVICES=void", "--mount",
                f"type=bind,src={self.cgroup},dst=/control", "--entrypoint", "python3",
                self.info["Image"], "-", json.dumps(values)], _CGROUP_WRITE.encode())
        else:
            raise PermissionError("target cgroup controls are not writable")
        actual = {name: (self.cgroup / name).read_text().strip() for name in values}
        if actual != values:
            raise RuntimeError(f"cgroup write did not read back: {actual}")

    async def _devices(self):
        devices = []
        ids = self.selector.get("gpu_ids")
        if not ids:
            env = await self.target.scope("process_environment", keys=["CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES"])
            visible = env.get("CUDA_VISIBLE_DEVICES")
            if visible is None:
                visible = env.get("NVIDIA_VISIBLE_DEVICES")
            if not visible or visible in ("all", "none", "void", "-1"):
                raise ValueError("declare gpu_ids or launch with an explicit CUDA_VISIBLE_DEVICES selection")
            ids = [ident.strip() for ident in visible.split(",")]
        for ident in ids:
            fields = "uuid,clocks.sm,utilization.gpu,clocks.max.sm,power.draw,power.limit"
            line = await self._gpu_command("-i", ident, f"--query-gpu={fields}", "--format=csv,noheader,nounits")
            values = [item.strip() for item in line.split(",")]
            if len(values) != 6 or not values[0].startswith("GPU-"):
                raise ValueError("device selector must identify exactly one physical NVIDIA GPU")
            clocks = await self._gpu_command("-i", ident, "--query-supported-clocks=graphics",
                                             "--format=csv,noheader,nounits")
            supported = sorted({int(value.strip()) for value in clocks.splitlines()})
            devices.append({"id": values[0], "clock_mhz": int(values[1]),
                            "utilization_percent": int(values[2]), "max_clock_mhz": int(values[3]),
                            "power_watts": float(values[4]), "power_limit_watts": float(values[5]),
                            "supported_clock_mhz": supported})
        if len({row["id"] for row in devices}) != len(devices):
            raise ValueError("device selectors refer to duplicate physical devices")
        return devices

    async def read(self):
        await self._resolve()
        metrics, devices = {}, []
        scope = {"container": self.info["Id"] if self.info else None, "pgid": self.target.pgid}
        if self.resource in ("cpu", "memory_high"):
            scope["cgroup"] = str(self.cgroup)
            if self.resource == "cpu":
                raw = (self.cgroup / "cpu.max").read_text().strip()
                quota, period = raw.split()
                settings = {"value": None if quota == "max" else int(quota) / int(period),
                            "raw": {"cpu.max": raw}}
                stat = _numbers(self.cgroup / "cpu.stat")
                metrics = {"cpu_seconds": stat["usage_usec"] / 1_000_000,
                           "throttled_periods": stat.get("nr_throttled", 0),
                           "throttled_seconds": stat.get("throttled_usec", 0) / 1_000_000}
                metrics.update({"cpu_pressure_" + k + "_seconds": v
                                for k, v in _pressure(self.cgroup / "cpu.pressure").items()})
            else:
                raw = (self.cgroup / "memory.high").read_text().strip()
                settings = {"value": None if raw == "max" else int(raw), "raw": {"memory.high": raw}}
                events_path = self.cgroup / "memory.events.local"
                events = _numbers(events_path if events_path.exists() else self.cgroup / "memory.events")
                stat = _numbers(self.cgroup / "memory.stat")
                metrics = {"memory_current_bytes": int((self.cgroup / "memory.current").read_text()),
                           "memory_anon_bytes": stat["anon"], "memory_high_events": events["high"],
                           "memory_oom_kill_events": events["oom_kill"],
                           "memory_pgscan": stat.get("pgscan", 0), "memory_pgsteal": stat.get("pgsteal", 0)}
                metrics.update({"memory_pressure_" + k + "_seconds": v
                                for k, v in _pressure(self.cgroup / "memory.pressure").items()})
        elif self.resource == "gpu_clock":
            devices = await self._devices()
            scope["gpu_ids"] = [row["id"] for row in devices]
            settings = {"value": None, "raw": {"locked_clock_policy_readable": False},
                        "declared_restore": self.selector.get("restore_clock")}
        else:
            interface = self.selector.get("interface", "eth0")
            data = await self._python(_NETWORK, {"action": "read", "interface": interface}, True)
            roots = [row for row in data["qdiscs"] if row.get("root")]
            if len(roots) > 1:
                raise RuntimeError("network interface has more than one root qdisc")
            root = roots[0] if roots else {"kind": "noqueue"}
            # tc's JSON rates are bytes per second, unlike the bit/s CLI input.
            rate = root.get("options", {}).get("rate")
            settings = {"value": rate * 8 if isinstance(rate, (float, int)) else None,
                        "raw": root}
            scope.update(interface=interface, netns=data["netns"])
            metrics = {"tx_bytes": data["tx_bytes"], "overlimits": root.get("overlimits", 0),
                       "drops": root.get("drops", 0), "backlog_bytes": root.get("backlog", 0)}
        # Proc reads supply identity facts, never application or system logs.
        sampled_at = time.monotonic()
        processes = await self.target.scope("members")
        return {"resource": self.resource, "scope": scope, "settings": settings, "metrics": metrics,
                "devices": devices, "processes": processes, "monotonic_seconds": sampled_at}

    async def apply(self, value, before):
        if not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
            raise ValueError("resource limit must be a finite positive number")
        await self._resolve(require_alive=True)
        if self.resource == "cpu":
            period = int(before["settings"]["raw"]["cpu.max"].split()[1])
            quota = round(value * period)
            if quota < 1000:
                raise ValueError("CPU quota must provide at least 1000 microseconds per period")
            self.mutation_started = True
            await self._write_cgroup({"cpu.max": f"{quota} {period}"})
        elif self.resource == "memory_high":
            page_size = os.sysconf("SC_PAGE_SIZE")
            rounded = int(value) // page_size * page_size
            if rounded < page_size:
                raise ValueError("memory.high must allow at least one page")
            self.mutation_started = True
            await self._write_cgroup({"memory.high": str(rounded)})
        elif self.resource == "gpu_clock":
            if "restore_clock" not in self.selector:
                raise ValueError("GPU clock restoration policy must be explicitly declared")
            clock = int(value)
            if value != clock or any(clock not in row["supported_clock_mhz"] for row in before["devices"]):
                raise ValueError("clock must be supported by every selected physical GPU")
            policy = self.selector["restore_clock"]
            if policy != "default" and any(policy not in row["supported_clock_mhz"] for row in before["devices"]):
                raise ValueError("restoration clock must be supported by every selected physical GPU")
            self.mutation_started = True
            for row in before["devices"]:
                await self._gpu_command("-i", row["id"], "-lgc", f"{clock},{clock}")
        else:
            if before["settings"]["raw"].get("kind") != "noqueue":
                raise ValueError("network rate control requires an unconfigured noqueue root")
            self.mutation_started = True
            await self._python(_NETWORK, {"action": "apply", "interface": self.selector.get("interface", "eth0"),
                                         "handle": self.network_handle, "value": int(value)}, True)
        after = await self.read()
        if self.resource == "gpu_clock":
            after["settings"]["value"] = int(value)
            after["settings"]["raw"]["accepted_graphics_clock_mhz"] = int(value)
        return after

    async def restore(self, before):
        await self._resolve()
        if not self.mutation_started:
            return await self.read()
        if self.resource in ("cpu", "memory_high"):
            await self._write_cgroup(before["settings"]["raw"])
        elif self.resource == "gpu_clock":
            policy = self.selector["restore_clock"]
            for row in before["devices"]:
                args = ["-rgc"] if policy == "default" else ["-lgc", f"{int(policy)},{int(policy)}"]
                await self._gpu_command("-i", row["id"], *args)
        else:
            await self._python(_NETWORK, {"action": "restore", "interface": self.selector.get("interface", "eth0"),
                                         "handle": self.network_handle}, True)
        after = await self.read()
        if self.resource in ("cpu", "memory_high") and after["settings"] != before["settings"]:
            raise RuntimeError("cgroup restoration did not read back")
        if self.resource == "network_rate" and after["settings"]["raw"].get("kind") != "noqueue":
            raise RuntimeError("network qdisc restoration did not read back")
        if self.resource == "gpu_clock":
            after["settings"]["raw"]["restore_command_accepted"] = True
        self.mutation_started = False
        return after
