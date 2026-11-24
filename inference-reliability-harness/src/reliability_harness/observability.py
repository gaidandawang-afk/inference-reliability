"""Scoped process resources and public engine gauges; no external logs."""
import math
import re
import time

from . import net
from .operations import object_schema


async def process_sample(args, ctx):
    return await ctx.target.scope("resources")


async def resources_sample(args, ctx):
    started = time.monotonic()
    result = await ctx.target.scope("resource_details", **args)
    return {**result, "started_at": started, "monotonic_seconds": time.monotonic()}


def register(registry):
    count = {"type": "integer", "minimum": 0}
    row = object_schema({key: count for key in ("pid", "start_time", "rss_bytes", "fds", "threads")})
    registry.add("harness.process.sample", object_schema({}), object_schema({
        "pgid": count, "monotonic_seconds": {"type": "number", "minimum": 0},
        "processes": {"type": "array", "minItems": 1, "items": row},
        "rss_bytes": count, "fds": count, "threads": count}),
        "Sample live processes in the owned target group from /proc. Sum RSS (shared pages may be "
        "counted repeatedly), file descriptor counts and thread counts. Preserve PID/start time. "
        "A disappearing process or unreadable field fails the sample; never substitute zero.", process_sample)
    nullable_number = {"type": ["number", "null"], "minimum": 0}
    timestamp = {"type": "number", "minimum": 0}
    registry.add("harness.resources.sample", object_schema({
        "paths": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "gpu_ids": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "exclusive_cgroup": {"type": "boolean"},
        "exclusive_netns": {"type": "boolean"},
    }, []), object_schema({
        "pgid": count, "monotonic_seconds": {"type": "number", "minimum": 0},
        "started_at": {"type": "number", "minimum": 0},
        "processes": {"type": "array", "items": {"type": "object"}},
        "metrics": {"type": "object", "additionalProperties": nullable_number},
        "metric_times": {"type": "object", "additionalProperties": timestamp},
        "devices": {"type": "array", "items": object_schema({
            "id": {"type": "string"}, "used_bytes": count, "total_bytes": count,
            "monotonic_seconds": timestamp})},
        "io_devices": {"type": "array", "items": {"type": "object", "properties": {
            "device": {"type": "string"}, "rbytes": count, "wbytes": count, "rios": count, "wios": count,
            "raw": {"type": "string"}, "monotonic_seconds": timestamp},
            "required": ["device", "raw", "monotonic_seconds"]}},
        "network_interfaces": {"type": "array", "items": object_schema({
            "name": {"type": "string"}, "is_loopback": {"type": "boolean"},
            "rx_bytes": count, "tx_bytes": count, "monotonic_seconds": timestamp})},
        "sockets": {"type": "array", "items": object_schema({
            "protocol": {"enum": ["tcp", "tcp6", "udp", "udp6"]}, "state": {"type": "string"},
            "inode": {"type": "string"}, "tx": count, "rx": count,
            "units": {"enum": ["connections", "data_bytes", "memory_bytes"]}})},
        "sources": {"type": "object", "additionalProperties": {"type": "string"}},
        "errors": {"type": "object", "additionalProperties": {"type": "string"}},
    }), "Read scoped process, cgroup, filesystem, network and device resource counters. "
        "paths declare service-owned storage roots; gpu_ids declare exclusively assigned devices. "
        "exclusive_cgroup/exclusive_netns declare the entire container scope dedicated to this run; "
        "its helper processes are included in aggregate counters. "
        "Absent, unreadable or unassignable fields are null with an error. CPU/IO/network/link "
        "counters are cumulative; callers compute interval differences. Memory fields require "
        "cgroup accounting; CPU/IO can fall back to process counters. process_cpu_seconds always "
        "sums only the owned process group, excluding container helpers; each process preserves "
        "cpu_sampled_at and cpu_tick_seconds. Match PID/start_time before differencing: process "
        "exit removes its counter from the group sum. Per-process RSS/shared memory "
        "are diagnostics. Anonymous memory is separate from total cgroup memory. CPU capacity uses "
        "target affinity, effective cpuset and visible ancestor quotas. IO includes operation counts; "
        "network separates loopback/other interfaces. socket_bytes equals tcp_queue_bytes (non-LISTEN "
        "TCP data); udp_memory_bytes is separate kernel memory accounting. devices preserve per-GPU "
        "used/total bytes. metric_times records each group's actual read time in the same host Linux "
        "monotonic clock as load operations; container time namespaces must not change that clock. "
        "Outer timestamps bracket the call; sources identify accounting interfaces.", resources_sample)


METRICS = {
    "sglang": {"running": "sglang:num_running_reqs", "waiting": "sglang:num_queue_reqs",
               "kv_used_ratio": "sglang:token_usage"},
    "vllm": {"running": "vllm:num_requests_running", "waiting": "vllm:num_requests_waiting",
             "kv_used_ratio": "vllm:gpu_cache_usage_perc"},
}
SAMPLE = re.compile(r'([^\s{]+)(?:\{(.*)\})?\s+(\S+)(?:\s+\S+)?')


def parse_gauges(body, names):
    result = {key: [] for key in names}
    for line in body.splitlines():
        match = SAMPLE.fullmatch(line.strip())
        if not match or match[1] not in names.values():
            continue
        value = float(match[3])
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid gauge: {line}")
        key = next(key for key, name in names.items() if name == match[1])
        result[key].append({"labels": match[2] or "", "value": value})
    return result


def bind_metrics(registry, engine):
    async def sample(args, ctx):
        response = await net.http_request(ctx.target, "GET", "/metrics")
        if response["status_code"] != 200 or not isinstance(response["body"], str):
            raise ValueError("metrics endpoint did not return HTTP 200 text")
        return {"monotonic_seconds": time.monotonic(), **parse_gauges(response["body"], METRICS[engine])}
    registry.bind("inference.metrics", sample, implementation_id=f"{engine}.inference.metrics")
