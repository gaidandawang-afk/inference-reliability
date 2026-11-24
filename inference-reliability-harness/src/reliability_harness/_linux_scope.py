"""Run in the target PID namespace. Only JSON results cross the boundary."""

import errno
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time


def group_member(proc, pgid):
    try:
        stat = (proc / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        if int(stat[2]) != pgid or stat[0] in (b"Z", b"X"):
            return None
        title = (proc / "cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
        # /proc/PID/stat field 22 is the process start time in clock ticks.
        return {"pid": int(proc.name), "pgid": pgid, "title": title, "start_time": int(stat[19])}
    except (FileNotFoundError, ProcessLookupError):
        return None


def group_processes(pgid):
    rows = []
    for proc in Path("/proc").iterdir():
        if proc.name.isdigit():
            member = group_member(proc, pgid)
            if member is not None:
                rows.append(member)
    return sorted(rows, key=lambda row: row["pid"])


def sample_resources(rows, pgid):
    samples = []
    for member in rows:
        proc = Path(f"/proc/{member['pid']}")
        status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
        sample = {"pid": member["pid"], "start_time": member["start_time"],
                  "rss_bytes": int(status["VmRSS"].split()[0]) * 1024,
                  "fds": len(list((proc / "fd").iterdir())), "threads": int(status["Threads"])}
        if group_member(proc, pgid) != member:
            raise RuntimeError("process identity changed during resource sampling")
        samples.append(sample)
    if not samples:
        raise RuntimeError("no live processes to sample")
    return {"pgid": pgid, "monotonic_seconds": time.monotonic(), "processes": samples,
            **{key: sum(row[key] for row in samples) for key in ("rss_bytes", "fds", "threads")}}


RESOURCE_FIELDS = (
    "host_memory_bytes", "cpu_seconds", "process_cpu_seconds", "fd_count", "task_count", "disk_bytes",
    "disk_inodes", "io_read_bytes", "io_write_bytes", "network_rx_bytes",
    "network_tx_bytes", "socket_bytes", "device_memory_bytes", "shared_memory_bytes",
    "mapping_count", "kernel_memory_bytes", "conntrack_count", "device_tx_bytes",
    "device_rx_bytes",
    "anonymous_memory_bytes", "cpu_capacity_cores", "io_read_operations", "io_write_operations",
    "network_loopback_rx_bytes", "network_loopback_tx_bytes", "network_other_rx_bytes",
    "network_other_tx_bytes", "tcp_queue_bytes", "udp_memory_bytes",
)


def _read_status(proc):
    return dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())


def _size(status, key):
    return int(status[key].split()[0]) * 1024


def _process_resources(member, pgid):
    proc = Path(f"/proc/{member['pid']}")
    status = _read_status(proc)
    raw_stat = (proc / "stat").read_bytes()
    cpu_sampled_at = time.monotonic()
    stat = raw_stat.rsplit(b") ", 1)[1].split()
    cpu_tick_seconds = 1 / os.sysconf("SC_CLK_TCK")
    io = dict(line.split(":", 1) for line in (proc / "io").read_text().splitlines())
    fds = list((proc / "fd").iterdir())
    sockets, deleted = set(), {}
    for fd in fds:
        try:
            target = os.readlink(fd)
            if target.startswith("socket:["):
                sockets.add(target[8:-1])
            elif target.endswith(" (deleted)"):
                info = fd.stat()
                deleted[(info.st_dev, info.st_ino)] = (info.st_blocks * 512, target[:-10])
        except FileNotFoundError:
            # Descriptor closure during enumeration is normal.
            continue
    row = {**member, "rss_bytes": _size(status, "VmRSS"), "fds": len(fds),
           "threads": int(status["Threads"]), "shared_memory_bytes": _size(status, "RssShmem"),
           "kernel_memory_bytes": _size(status, "VmPTE"),
           "cpu_seconds": (int(stat[11]) + int(stat[12])) * cpu_tick_seconds,
           "cpu_sampled_at": cpu_sampled_at, "cpu_tick_seconds": cpu_tick_seconds,
           "mapping_count": len((proc / "maps").read_text().splitlines()),
           "io_read_bytes": int(io["read_bytes"]), "io_write_bytes": int(io["write_bytes"])}
    current = group_member(proc, pgid)
    if current is None or any(current[key] != member[key] for key in ("pid", "pgid", "start_time")):
        raise RuntimeError("process identity changed during sampling")
    return row, sockets, deleted


def _storage_usage(paths, deleted):
    if not paths:
        raise ValueError("no service-owned storage paths supplied")
    roots = [Path(raw) for raw in paths]
    if any(not root.is_absolute() for root in roots):
        raise ValueError("storage paths must be absolute")
    files = {identity: size for identity, (size, name) in deleted.items()
             if any(Path(name) == root or root in Path(name).parents for root in roots)}
    def add(path):
        info = path.lstat()
        files[(info.st_dev, info.st_ino)] = info.st_blocks * 512
    for path in roots:
        add(path)
        if path.is_dir() and not path.is_symlink():
            def on_error(error):
                raise error
            for root, dirs, names in os.walk(path, followlinks=False, onerror=on_error):
                for name in dirs + names:
                    add(Path(root) / name)
    return sum(files.values()), len(files)


def _socket_queues(inodes):
    rows = []
    for protocol in ("tcp", "tcp6", "udp", "udp6"):
        table = Path("/proc/net") / protocol
        if not table.exists():
            continue
        for line in table.read_text().splitlines()[1:]:
            fields = line.split()
            if fields[9] in inodes:
                tx, rx = fields[4].split(":")
                units = ("connections" if fields[3] == "0A" else "data_bytes") if protocol.startswith("tcp") else "memory_bytes"
                rows.append({"protocol": protocol, "state": fields[3], "inode": fields[9],
                             "tx": int(tx, 16), "rx": int(rx, 16), "units": units})
    return rows


def _network_interfaces():
    output = Path("/proc/net/dev").read_text()
    sampled_at = time.monotonic()
    rows = []
    for line in output.splitlines()[2:]:
        name, data = line.split(":", 1)
        name, fields = name.strip(), data.split()
        flags = int((Path("/sys/class/net") / name / "flags").read_text().strip(), 16)
        rows.append({"name": name, "is_loopback": bool(flags & 0x8), "rx_bytes": int(fields[0]),
                     "tx_bytes": int(fields[8]), "monotonic_seconds": sampled_at})
    return rows


def _cpu_list(value):
    cpus = set()
    for part in value.strip().split(","):
        if part:
            ends = part.split("-")
            cpus.update(range(int(ends[0]), int(ends[-1]) + 1))
    return cpus


def _cpu_capacity(rows, folder, root=Path("/sys/fs/cgroup")):
    # sched_getaffinity already includes online CPUs and the effective cpuset.
    cpus = set().union(*(os.sched_getaffinity(row["pid"]) for row in rows))
    cpuset = folder / "cpuset.cpus.effective"
    if cpuset.exists():
        cpus &= _cpu_list(cpuset.read_text())
    if not cpus:
        raise ValueError("no effective target CPUs")
    limits = [len(cpus)]
    if folder != root and root not in folder.parents:
        raise ValueError("cgroup is outside the visible cgroup mount")
    current = folder
    while True:
        maximum = current / "cpu.max"
        if maximum.exists():
            quota, period = maximum.read_text().split()
            if quota != "max":
                value = int(quota) / int(period)
                if value <= 0:
                    raise ValueError("invalid cgroup CPU quota")
                limits.append(value)
        elif current != root:
            # No cpu.max is valid only when the parent has not enabled this controller.
            enabled = (current.parent / "cgroup.subtree_control").read_text().split()
            if "cpu" in enabled:
                raise ValueError("enabled CPU controller has no readable cpu.max")
        if current == root:
            break
        current = current.parent
    return min(limits)


def _exclusive_netns(rows, declared=False):
    expected = os.readlink(f"/proc/{rows[0]['pid']}/ns/net")
    if any(os.readlink(f"/proc/{row['pid']}/ns/net") != expected for row in rows):
        raise ValueError("service spans multiple network namespaces")
    own = {row["pid"] for row in rows}
    if expected != os.readlink("/proc/self/ns/net"):
        raise ValueError("network namespace differs from sampling namespace")
    if not declared:
        # A container may hide other users of the host namespace.
        if expected == os.readlink("/proc/1/ns/net"):
            raise ValueError("network namespace includes PID 1; exclusivity was not declared")
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit() or int(proc.name) in own | {os.getpid()}:
                continue
            try:
                if os.readlink(proc / "ns/net") == expected:
                    raise ValueError("network namespace is shared with another process group")
            except FileNotFoundError:
                continue
    return expected + (" (declared exclusive; includes container helpers)" if declared else " (process-owned)")


def _cgroup_folder(rows, declared=False):
    groups = set()
    for row in rows:
        entries = Path(f"/proc/{row['pid']}/cgroup").read_text().splitlines()
        groups.add(next(line[3:] for line in entries if line.startswith("0::")))
    if len(groups) != 1:
        raise ValueError("service spans multiple cgroups")
    relative = groups.pop()
    if relative == "/" and not declared:
        raise ValueError("root cgroup exclusivity was not declared")
    folder = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if not (folder / "cgroup.procs").is_file() and declared:
        own = Path("/proc/self/cgroup").read_text().splitlines()
        if "0::" + relative in own:
            folder = Path("/sys/fs/cgroup")
    if declared:
        return folder
    members = {int(line) for line in (folder / "cgroup.procs").read_text().splitlines()}
    def on_error(error):
        raise error
    for root, dirs, _ in os.walk(folder, onerror=on_error):
        for name in dirs:
            members.update(int(line) for line in (Path(root) / name / "cgroup.procs").read_text().splitlines())
    if not members or not members <= {row["pid"] for row in rows}:
        raise ValueError("cgroup includes processes outside the target")
    return folder


def _cgroup_resources(rows, declared=False):
    folder = _cgroup_folder(rows, declared)
    values, errors, times, devices = {}, {}, {}, []
    try:
        values["host_memory_bytes"] = int((folder / "memory.current").read_text())
        times["host_memory_bytes"] = time.monotonic()
    except (OSError, ValueError) as exc:
        errors["host_memory_bytes"] = str(exc)
    try:
        stats = dict(line.split() for line in (folder / "memory.stat").read_text().splitlines())
        sampled_at = time.monotonic()
        for metric, fields in (("anonymous_memory_bytes", ("anon",)), ("shared_memory_bytes", ("shmem",)),
                               ("kernel_memory_bytes", ("pagetables", "slab_unreclaimable"))):
            try:
                values[metric] = sum(int(stats[field]) for field in fields)
                times[metric] = sampled_at
            except (ValueError, KeyError) as exc:
                errors[metric] = str(exc)
    except (OSError, ValueError, KeyError) as exc:
        for key in ("anonymous_memory_bytes", "shared_memory_bytes", "kernel_memory_bytes"):
            if key not in values:
                errors[key] = str(exc)
    try:
        stats = dict(line.split() for line in (folder / "cpu.stat").read_text().splitlines())
        values["cpu_seconds"] = int(stats["usage_usec"]) / 1000000
        times["cpu_seconds"] = time.monotonic()
    except (OSError, ValueError, KeyError) as exc:
        errors["cpu_seconds"] = str(exc)
    try:
        values["cpu_capacity_cores"] = _cpu_capacity(rows, folder)
        times["cpu_capacity_cores"] = time.monotonic()
    except (OSError, ValueError, AttributeError) as exc:
        errors["cpu_capacity_cores"] = str(exc)
    try:
        output = (folder / "io.stat").read_text()
        sampled_at = time.monotonic()
        for line in output.splitlines():
            ident, *parts = line.split()
            fields = {key: int(value) for key, value in (part.split("=") for part in parts)}
            devices.append({"device": ident, **fields, "raw": line, "monotonic_seconds": sampled_at})
        for metric, field in (("io_read_bytes", "rbytes"), ("io_write_bytes", "wbytes"),
                              ("io_read_operations", "rios"), ("io_write_operations", "wios")):
            values[metric] = sum(device[field] for device in devices)
            times[metric] = sampled_at
    except (OSError, ValueError, KeyError) as exc:
        for key in ("io_read_bytes", "io_write_bytes", "io_read_operations", "io_write_operations"):
            if key not in values:
                errors[key] = str(exc)
    source = f"exclusive cgroup v2 {folder}"
    if declared:
        source += " (declared exclusive; includes container helpers)"
    return values, errors, source, times, devices


def _device_resources(rows, gpu_ids):
    """Read driver counters only for declared devices or attributable compute PIDs."""
    if gpu_ids:
        output = subprocess.check_output(
            ["nvidia-smi", "-i", ",".join(gpu_ids), "--query-gpu=uuid,memory.used,memory.total",
             "--format=csv,noheader,nounits"], text=True, timeout=5, stderr=subprocess.DEVNULL)
        sampled_at = time.monotonic()
        devices = [[part.strip() for part in line.split(",")] for line in output.splitlines() if line.strip()]
        if len(devices) != len(set(gpu_ids)) or len({device[0] for device in devices}) != len(devices):
            raise ValueError("driver did not report every declared device")
        return [{"id": gpu, "used_bytes": int(memory) * 1024 * 1024, "total_bytes": int(total) * 1024 * 1024,
                 "monotonic_seconds": sampled_at} for gpu, memory, total in devices]
    owned = {row["pid"] for row in rows}
    command = ["nvidia-smi", "--query-compute-apps=pid,gpu_uuid,used_memory",
               "--format=csv,noheader,nounits"]
    output = subprocess.check_output(command, text=True, timeout=5, stderr=subprocess.DEVNULL)
    sampled_at = time.monotonic()
    apps = [line.strip().split(", ") for line in output.splitlines() if line.strip()]
    attributed = [(int(pid), gpu, int(memory)) for pid, gpu, memory in apps if int(pid) in owned]
    if not attributed:
        raise ValueError("driver PIDs cannot be attributed to target; supply exclusive gpu_ids")
    ids = sorted({gpu for _, gpu, _ in attributed})
    output = subprocess.check_output(["nvidia-smi", "-i", ",".join(ids), "--query-gpu=uuid,memory.total",
                                      "--format=csv,noheader,nounits"], text=True, timeout=5, stderr=subprocess.DEVNULL)
    capacities = {gpu.strip(): int(total) * 1024 * 1024 for gpu, total in
                  (line.split(",") for line in output.splitlines() if line.strip())}
    if set(capacities) != set(ids):
        raise ValueError("driver did not report capacity for every attributed device")
    return [{"id": gpu, "used_bytes": sum(memory for _, device, memory in attributed if device == gpu) * 1024 * 1024,
             "total_bytes": capacities[gpu], "monotonic_seconds": sampled_at} for gpu in ids]


def _device_links(gpu_ids):
    if not gpu_ids:
        raise ValueError("exclusive gpu_ids required for device-link counters")
    received = transmitted = 0
    for ident in gpu_ids:
        output = subprocess.check_output(["nvidia-smi", "nvlink", "-gt", "d", "-i", ident],
                                         text=True, timeout=5, stderr=subprocess.DEVNULL)
        links = {}
        for line in output.splitlines():
            if "Link" not in line:
                continue
            match = re.fullmatch(r"\s*Link (\d+): Data (Tx|Rx): (\d+) KiB\s*", line)
            if match is None:
                raise ValueError(f"unsupported or incomplete NVLink counter: {line.strip()}")
            link, direction, count = match.groups()
            pair = links.setdefault(link, {})
            if direction in pair:
                raise ValueError("duplicate NVLink counter")
            pair[direction] = int(count) * 1024
        if not links or any(set(pair) != {"Tx", "Rx"} for pair in links.values()):
            raise ValueError("driver did not report paired NVLink byte counters")
        transmitted += sum(pair["Tx"] for pair in links.values())
        received += sum(pair["Rx"] for pair in links.values())
    return transmitted, received


def sample_resource_details(rows, pgid, paths=(), gpu_ids=(), exclusive_cgroup=False, exclusive_netns=False):
    started = time.monotonic()
    metrics = dict.fromkeys(RESOURCE_FIELDS)
    sources, errors, metric_times = {}, {}, {}
    io_devices, network_interfaces, socket_rows, devices = [], [], [], []
    samples, sockets, deleted = [], set(), {}
    for member in rows:
        try:
            row, opened_sockets, opened_deleted = _process_resources(member, pgid)
            samples.append(row)
            sockets.update(opened_sockets)
            deleted.update(opened_deleted)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            errors[f"process:{member['pid']}"] = str(exc)
    process_time = time.monotonic()
    complete = bool(rows) and len(samples) == len(rows)
    if complete:
        mapping = {"cpu_seconds": "cpu_seconds", "process_cpu_seconds": "cpu_seconds",
                   "fd_count": "fds", "task_count": "threads", "io_read_bytes": "io_read_bytes",
                   "io_write_bytes": "io_write_bytes", "mapping_count": "mapping_count"}
        for metric, field in mapping.items():
            metrics[metric] = sum(row[field] for row in samples)
            sources[metric] = f"owned process group /proc: sum({field})"
            metric_times[metric] = (max(row["cpu_sampled_at"] for row in samples)
                                    if field == "cpu_seconds" else process_time)
        try:
            values, missing, source, times, io_devices = _cgroup_resources(rows, exclusive_cgroup)
            metrics.update(values)
            metric_times.update(times)
            sources.update({field: source for field in values})
            for field, reason in missing.items():
                errors[field if metrics[field] is None else "cgroup:" + field] = reason
        except (OSError, ValueError, StopIteration, KeyError) as exc:
            reason = str(exc) or type(exc).__name__
            errors["cgroup"] = reason
            for field in ("host_memory_bytes", "anonymous_memory_bytes", "shared_memory_bytes", "kernel_memory_bytes",
                          "cpu_capacity_cores", "io_read_operations", "io_write_operations"):
                errors[field] = reason
        try:
            socket_rows = _socket_queues(sockets)
            sampled_at = time.monotonic()
            metrics["tcp_queue_bytes"] = sum(row["tx"] + row["rx"] for row in socket_rows if row["units"] == "data_bytes")
            metrics["udp_memory_bytes"] = sum(row["tx"] + row["rx"] for row in socket_rows if row["units"] == "memory_bytes")
            metrics["socket_bytes"] = metrics["tcp_queue_bytes"]
            sources["socket_bytes"] = sources["tcp_queue_bytes"] = "owned TCP socket inodes: data queue bytes; LISTEN excluded"
            sources["udp_memory_bytes"] = "owned UDP socket inodes: kernel transmit/receive memory accounting bytes"
            metric_times.update({name: sampled_at for name in ("socket_bytes", "tcp_queue_bytes", "udp_memory_bytes")})
        except (OSError, ValueError) as exc:
            for name in ("socket_bytes", "tcp_queue_bytes", "udp_memory_bytes"):
                errors[name] = str(exc)
        try:
            namespace = _exclusive_netns(rows, exclusive_netns)
            network_interfaces = _network_interfaces()
            for direction in ("rx", "tx"):
                for label, selected in (("", network_interfaces),
                                        ("loopback_", [row for row in network_interfaces if row["is_loopback"]]),
                                        ("other_", [row for row in network_interfaces if not row["is_loopback"]])):
                    name = f"network_{label}{direction}_bytes"
                    metrics[name] = sum(row[f"{direction}_bytes"] for row in selected)
                    metric_times[name] = network_interfaces[0]["monotonic_seconds"] if network_interfaces else time.monotonic()
                    sources[name] = namespace + ": " + (label.rstrip("_") or "all") + " interfaces"
            metrics["conntrack_count"] = int(Path("/proc/sys/net/netfilter/nf_conntrack_count").read_text())
            metric_times["conntrack_count"] = time.monotonic()
            sources["conntrack_count"] = namespace
        except (OSError, ValueError) as exc:
            for name in ("network_rx_bytes", "network_tx_bytes", "conntrack_count", "network_loopback_rx_bytes",
                         "network_loopback_tx_bytes", "network_other_rx_bytes", "network_other_tx_bytes"):
                if metrics[name] is None:
                    errors[name] = str(exc)
    try:
        metrics["disk_bytes"], metrics["disk_inodes"] = _storage_usage(paths, deleted)
        metric_times["disk_bytes"] = metric_times["disk_inodes"] = time.monotonic()
        sources["disk_bytes"] = sources["disk_inodes"] = "declared storage roots + target open-deleted inodes; deduplicated"
    except (OSError, ValueError) as exc:
        errors["disk_bytes"] = errors["disk_inodes"] = str(exc)
    try:
        if not rows:
            raise ValueError("no live target processes")
        devices = _device_resources(rows, gpu_ids)
        metrics["device_memory_bytes"] = sum(device["used_bytes"] for device in devices)
        metric_times["device_memory_bytes"] = max(device["monotonic_seconds"] for device in devices)
        sources["device_memory_bytes"] = "declared exclusive devices" if gpu_ids else "driver compute PIDs in target process group"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors["device_memory_bytes"] = str(exc)
    try:
        metrics["device_tx_bytes"], metrics["device_rx_bytes"] = _device_links(gpu_ids)
        metric_times["device_tx_bytes"] = metric_times["device_rx_bytes"] = time.monotonic()
        sources["device_tx_bytes"] = sources["device_rx_bytes"] = "declared exclusive GPUs: nvidia-smi nvlink -gt d cumulative KiB converted to bytes"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors["device_tx_bytes"] = errors["device_rx_bytes"] = str(exc) or type(exc).__name__
    for field, value in metrics.items():
        if value is None and field not in errors:
            errors[field] = "target process sample incomplete"
    return {"pgid": pgid, "started_at": started, "monotonic_seconds": time.monotonic(),
            "processes": samples, "metrics": metrics, "metric_times": metric_times,
            "io_devices": io_devices, "network_interfaces": network_interfaces, "sockets": socket_rows,
            "devices": devices, "sources": sources, "errors": errors}


def has_owner(pid, token):
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except (FileNotFoundError, ProcessLookupError):
        return False
    return ("RELIABILITY_HARNESS_GROUP=" + token).encode() in environ


def signal_process(pgid, token, member, signum, *, allow_exited=False):
    pid = member["pid"]
    proc = Path(f"/proc/{pid}")
    # The descriptor pins the selected process even if it exits and Linux
    # recycles its PID between the ownership check and signal delivery.
    fd = None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            fd = os.pidfd_open(pid)
        except OSError as exc:
            if exc.errno != errno.ENOSYS:
                raise
    try:
        if group_member(proc, pgid) != member or not has_owner(pid, token):
            if allow_exited:
                try:
                    state = (proc / "stat").read_bytes().rsplit(b") ", 1)[1].split()[0]
                except (FileNotFoundError, ProcessLookupError):
                    return False
                if state in (b"Z", b"X"):
                    return False
            raise RuntimeError(f"process {pid} changed or no longer belongs to group {pgid}")
        if fd is None:
            os.kill(pid, signum)
        else:
            signal.pidfd_send_signal(fd, signum)
        return True
    finally:
        if fd is not None:
            os.close(fd)


def _endpoint(raw):
    address, port = raw.split(":")
    packed = b"".join(int(address[i:i + 8], 16).to_bytes(4, sys.byteorder)
                      for i in range(0, len(address), 8))
    return _ip(ipaddress.ip_address(packed)), int(port, 16)


def _ip(address):
    ip = ipaddress.ip_address(address)
    return getattr(ip, "ipv4_mapped", None) or ip


def owns_connection(rows, server, client):
    """Check the live server-side TCP connection and its listening socket in this netns."""
    server = (_ip(server[0]), server[1])
    client = (_ip(client[0]), client[1])
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            lines = table.read_text().splitlines()[1:]
        except FileNotFoundError:
            continue
        listeners = set()
        connection_inode = None
        for line in lines:
            fields = line.split()
            local, remote, state = fields[1:4]
            if int(local.rsplit(":", 1)[1], 16) != server[1]:
                continue
            address, _ = _endpoint(local)
            if state == "0A" and (address == server[0] or address.is_unspecified):
                listeners.add(f"socket:[{fields[9]}]")
            elif state in ("01", "03") and address == server[0] and _endpoint(remote) == client:
                connection_inode = fields[9]
        if connection_inode is not None and listeners:
            # Before accept() the server socket has no file descriptor and
            # inode 0. Once accepted, verify that specific connection as well.
            if connection_inode != "0":
                listeners.add(f"socket:[{connection_inode}]")
            break
    else:
        return False
    for row in rows:
        try:
            for fd in Path(f"/proc/{row['pid']}/fd").iterdir():
                try:
                    listeners.discard(os.readlink(fd))
                    if not listeners:
                        return True
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def execute(action, args):
    if action == "spawn":
        revision = {}
        if commit := args.get("git_commit"):
            cwd = Path(args["cwd"]).resolve(strict=True)
            marker = cwd / ".harness-git-commit"
            if marker.is_file() and not (cwd / ".git").exists():
                actual = marker.read_text().strip()
            else:
                actual = subprocess.check_output(["git", "-C", str(cwd), "rev-parse", "--verify", "HEAD"],
                                                 text=True).strip()
            if actual != commit:
                raise ValueError(f"{cwd}: expected Git commit {commit}, found {actual}")
            revision = {"git_commit": actual, "cwd": str(cwd)}
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind(("0.0.0.0", args["port"]))
        env = {**os.environ, **args["env"], "RELIABILITY_HARNESS_GROUP": args["token"]}
        process = subprocess.Popen(
            args["argv"], cwd=args.get("cwd"), env=env, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return {"pgid": process.pid, **revision}

    pgid = args["pgid"]
    if action == "signal_process":
        allow_exited = args.get("allow_exited", False)
        try:
            delivered = signal_process(pgid, args["token"], args["member"], getattr(signal, args["signal"]),
                                       allow_exited=allow_exited)
        except ProcessLookupError:
            if not allow_exited:
                raise
            delivered = False
        return {"signal": args["signal"] if delivered else None}

    rows = group_processes(pgid)
    if action == "group_alive":
        return bool(rows)
    owned = any(has_owner(row["pid"], args["token"]) for row in rows)
    if action == "stop":
        sent = None
        if owned:
            try:
                os.killpg(pgid, getattr(signal, args["signal"]))
                sent = args["signal"]
            except ProcessLookupError:
                pass
        return {"pgid": pgid, "signal": sent}
    if rows and not owned:
        raise RuntimeError(f"process group {pgid} does not belong to this target")
    if action == "members":
        return rows
    if action == "process_environment":
        if not any(row["pid"] == pgid for row in rows):
            raise RuntimeError("managed process group leader is no longer present")
        values = dict(item.split(b"=", 1) for item in Path(f"/proc/{pgid}/environ").read_bytes().split(b"\0")
                      if b"=" in item)
        return {key: values[key.encode()].decode() if key.encode() in values else None for key in args["keys"]}
    if action == "resources":
        return sample_resources(rows, pgid)
    if action == "resource_details":
        return sample_resource_details(rows, pgid, args.get("paths", []), args.get("gpu_ids", []),
                                       args.get("exclusive_cgroup", False), args.get("exclusive_netns", False))
    if action == "owns_connection":
        return owns_connection(rows, args["server"], args["client"])

    raise ValueError(f"unknown scope action {action}")


if __name__ == "__main__":
    print(json.dumps(execute(sys.argv[1], json.loads(sys.argv[2]))))
