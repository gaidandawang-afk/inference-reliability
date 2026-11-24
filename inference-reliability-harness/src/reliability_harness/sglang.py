"""SGLang observations and controls through the public HTTP API and owned PGID."""

import asyncio
import re
import time
from uuid import uuid4

import httpx

from . import net, streaming


async def generate(args, ctx):
    payload = {
        "text": args["text"], "routed_dp_rank": int(args["dp_rank"]),
        "sampling_params": {"max_new_tokens": int(args["max_new_tokens"]), "temperature": args["temperature"]},
    }
    response = await net.http_request(ctx.target, "POST", "/generate", payload, timeout=180)
    body = response["body"]
    reason = None
    if response["status_code"] >= 400 and isinstance(body, dict):
        reason = next((body[key] for key in ("message", "detail") if isinstance(body.get(key), str)), None)
    inactive = re.fullmatch(r"routed_dp_rank=([0-9]+) is not active", reason or "")
    error_kind = None
    if inactive:
        error_kind = "inactive_rank"
    elif reason == "fault_tolerance_paused":
        error_kind = "paused"
    document = body if isinstance(body, dict) else {}
    meta = document.get("meta_info")
    meta = meta if isinstance(meta, dict) else {}
    return {**response, "dp_rank": meta.get("dp_rank"), "completion_tokens": meta.get("completion_tokens"),
            "output_ids": document.get("output_ids"), "error_reason": reason,
            "error_kind": error_kind, "error_dp_rank": int(inactive[1]) if inactive else None}


async def read_topology(target, timeout=5):
    result = await net.http_request(target, "GET", "/v1/fault_tolerance/status", timeout=timeout)
    body = result["body"]
    if result["status_code"] != 200 or not isinstance(body, dict):
        raise RuntimeError(f"FT status response {result!r}")
    engines = body.get("engines")
    version, count = body.get("schema_version"), body.get("total_engines")
    if (isinstance(version, bool) or version != 1 or not isinstance(engines, list)
            or isinstance(count, bool) or count != len(engines)):
        raise ValueError(f"invalid FT topology: {body!r}")
    states = {}
    for item in engines:
        if not isinstance(item, dict) or type(item.get("id")) != int or not isinstance(item.get("status"), str):
            raise ValueError(f"invalid FT engine entry {item!r}")
        key = str(item["id"])
        if key in states:
            raise ValueError(f"duplicate FT engine id {key}")
        states[key] = item["status"]
    return {"states": states, "last_ft_request_id": body.get("last_ft_request_id"),
            "ft_error": body.get("ft_error"), "body": body}


async def poll_topology(target, seconds, decide):
    deadline = time.monotonic() + seconds
    last = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if last is None:
                raise TimeoutError("FT status deadline expired without an observation")
            return last, False
        try:
            observation = await read_topology(target, timeout=min(remaining, 5))
        except httpx.TransportError:
            observation = None
        if observation is not None:
            last = observation
            matched = decide(observation)
            if matched is not None:
                return last, matched
        await asyncio.sleep(max(0, min(1, deadline - time.monotonic())))


async def wait_topology(args, ctx):
    def decide(observation):
        if "request_id" in args:
            if args["request_id"] != observation["last_ft_request_id"]:
                return None
            if observation["ft_error"]:
                return False
        return True if observation["states"] == args["states"] else None

    last, matched = await poll_topology(ctx.target, args["wait_seconds"], decide)
    no_fault = last["ft_error"] == "scale_down_requires_unresolved_expected_dp_fault"
    return {**last, "matched": matched, "error_kind": "no_failed_rank" if no_fault else None}


async def rank_status(args, ctx):
    rank = int(args["dp_rank"])
    states = (await read_topology(ctx.target))["states"]
    return {"id": rank, "status": states[str(rank)]}


async def wait_rank_status(args, ctx):
    rank = int(args["dp_rank"])
    key = str(rank)
    last, _ = await poll_topology(
        ctx.target, args["wait_seconds"],
        lambda obs: True if obs["states"][key] == args["until_status"] else None,
    )
    return {"id": rank, "status": last["states"][key]}


async def submit_scale_down(args, ctx):
    request_id = "scale-down-" + uuid4().hex
    ranks = [int(rank) for rank in args["removed_dp_ranks"]]
    payload = {"instruction": "scale_down", "params": {"removed_dp_ranks": ranks},
               "request_id": request_id}
    response = await net.http_request(ctx.target, "POST", "/v1/fault_tolerance/apply", payload)
    body = response["body"]
    return {"request_id": request_id, **response,
            "acknowledged_request_id": body.get("request_id") if isinstance(body, dict) else None}


async def _scheduler_processes(target):
    matches = []
    for member in await target.scope("members"):
        title = member["title"]
        if title != "sglang::scheduler" and not title.startswith("sglang::scheduler_"):
            continue
        # SGLang puts the routed DP rank first; a later MOE_DP identifies
        # a different parallel dimension.
        rank = re.match(r"sglang::scheduler_DP([0-9]+)(?:_|$)", title)
        row = {"pid": member["pid"], "pgid": member["pgid"], "title": title,
               "dp_rank": int(rank[1]) if rank else None}
        matches.append((member, row))
    return matches


async def schedulers(args, ctx):
    rows = [row for _, row in await _scheduler_processes(ctx.target)]
    rows.sort(key=lambda row: (row["dp_rank"] is None, row["dp_rank"], row["pid"]))
    return {"count": len(rows), "rows": rows}


async def kill_rank(args, ctx):
    rank = args["dp_rank"]
    matches = [(member, row) for member, row in await _scheduler_processes(ctx.target)
               if row["dp_rank"] == rank]
    if len(matches) != 1:
        raise RuntimeError(f"DP{rank} has {len(matches)} matching schedulers in group {ctx.target.pgid}")
    member, row = matches[0]
    sent = await ctx.target.scope("signal_process", member=member, signal="SIGKILL")
    return {**row, **sent}


async def kill_group(args, ctx):
    rank = int(args["dp_rank"])
    workers = [(member, row) for member, row in await _scheduler_processes(ctx.target)
               if row["dp_rank"] == rank]
    if not workers:
        raise RuntimeError(f"DP{rank} has no matching schedulers in group {ctx.target.pgid}")
    workers.sort(key=lambda pair: pair[1]["pid"])
    signalled = []
    for member, row in workers:
        receipt = await ctx.target.scope("signal_process", member=member, signal="SIGKILL", allow_exited=True)
        if receipt["signal"] == "SIGKILL":
            signalled.append(row["pid"])
    if not signalled:
        raise RuntimeError(f"all schedulers of DP{rank} exited before SIGKILL delivery")
    return {"dp_rank": rank, "signal": "SIGKILL", "rows": [row for _, row in workers],
            "signalled_pids": signalled}


def register(registry):
    from . import load
    load.bind(registry, "sglang")
    from .observability import bind_metrics
    bind_metrics(registry, "sglang")
    for name, handler in (
        ("ft.status", rank_status),
        ("ft.wait_status", wait_rank_status),
        ("ft.wait_topology", wait_topology),
        ("ft.submit_scale_down", submit_scale_down),
        ("rank.schedulers", schedulers),
        ("rank.kill", kill_rank),
        ("rank.kill_group", kill_group),
        ("inference.generate", generate),
    ):
        registry.bind(name, handler, implementation_id="sglang." + name)
    streaming.register(registry)
