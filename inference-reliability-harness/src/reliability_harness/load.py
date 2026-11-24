"""Reusable request sources and asynchronous load; observations stay in memory."""
import asyncio
from contextlib import AsyncExitStack
import json
import math
from uuid import uuid4

import httpx

from . import net, streaming
from .operations import object_schema


def sample_text(source, index):
    """Deterministic small sources with distinct prefixes, independent of case IDs."""
    prefix = f"Workload {index}:"
    if source == "long_text":
        return prefix + (f" section{index}" * 1200) + " Continue."
    if source == "mixed_text" and index % 2:
        return prefix + " Continue the alphabet: A, B, C,"
    return prefix + " Continue counting integers: 1, 2, 3,"


def request_record(index, scheduled_at, budget):
    return {"index": index, "scheduled_at": scheduled_at, "sent_at": None,
            "first_output_at": None, "end_at": None, "budget": budget,
            "rid": None, "status_code": None, "prompt_tokens": None,
            "completion_tokens": 0, "rid_consistent": True, "done": False,
            "ended": False, "finish_type": None, "error": None,
            "output_events": [], "not_sent_reason": None}


async def receive(target, engine, model, text, record, timeout):
    """Consume one complete response immediately, using the existing protocol parsers."""
    from .vllm import CompletionStream

    budget = record["budget"]
    rid = uuid4().hex if engine == "sglang" else None
    if engine == "sglang":
        path = "/generate"
        body = {"rid": rid, "text": text, "stream": True, "sampling_params": {
            "temperature": 0, "max_new_tokens": budget, "ignore_eos": True}}
    else:
        path = "/v1/completions"
        body = {"model": model, "prompt": text, "stream": True, "temperature": 0,
                "max_tokens": budget, "ignore_eos": True,
                "stream_options": {"include_usage": True, "continuous_usage_stats": True}}
    record["rid"] = rid
    async with AsyncExitStack() as connection:
        response = await connection.enter_async_context(net.open_response(
            target, "POST", path, body, timeout=httpx.Timeout(timeout)))
        record["status_code"] = response.status_code
        media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if response.status_code != 200 or media != "text/event-stream":
            record["error"] = {"type": "response", "message": (await response.aread()).decode(errors="replace")}
            record["ended"] = True
            return
        stream_type = streaming.GenerationStream if engine == "sglang" else CompletionStream
        stream = stream_type(connection, response, rid, budget)
        while True:
            data = await stream._event()
            now = asyncio.get_running_loop().time()
            if data is None or data == "[DONE]":
                record["done"] = data == "[DONE]"
                record["ended"] = True
                record["error"] = stream.error or record["error"]
                break
            event = json.loads(data)
            if "error" in event:
                record["error"] = event["error"]
                continue
            if engine == "vllm" and stream.rid is None:
                stream.rid = event.get("id")
                if not isinstance(stream.rid, str) or not stream.rid:
                    raise ValueError("response has no request ID")
            previous = stream.tokens
            stream.consume(event)
            meta = event.get("meta_info", {}) if engine == "sglang" else event.get("usage", {})
            if type(meta.get("prompt_tokens")) is int:
                record["prompt_tokens"] = meta["prompt_tokens"]
            if stream.tokens > previous:
                if record["first_output_at"] is None:
                    record["first_output_at"] = now
                record["output_events"].append({"at": now, "completion_tokens": stream.tokens})
            record.update(rid=stream.rid, completion_tokens=stream.tokens,
                          rid_consistent=stream.rid_consistent, finish_type=stream.finish_type)


class Load:
    def __init__(self, target, engine, model, args):
        self.target, self.engine, self.model, self.args = target, engine, model, dict(args)
        self.handle_id = uuid4().hex
        self.started_at = asyncio.get_running_loop().time()
        periodic = args["pattern"] == "constant_rate"
        count = math.ceil(args["duration_seconds"] * args["requests_per_second"]) if periodic else args["request_count"]
        self.end_at = self.started_at + args["duration_seconds"] if periodic else None
        self.requests = [request_record(i, self.started_at + (i / args["requests_per_second"] if periodic else 0),
                                        args["max_new_tokens"]) for i in range(count)]
        self.active = set()
        self.stopped = asyncio.Event()
        self.sending_done = False
        self.ended_at = None
        self.task = asyncio.create_task(self.run())

    async def wait_until(self, when):
        delay = when - asyncio.get_running_loop().time()
        if delay > 0 and not self.stopped.is_set():
            try:
                await asyncio.wait_for(self.stopped.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def request(self, row):
        if self.stopped.is_set():
            row["not_sent_reason"] = "stopped"
            return
        timeout = self.args.get("request_timeout_seconds", 90)
        row["sent_at"] = asyncio.get_running_loop().time()
        try:
            await asyncio.wait_for(receive(self.target, self.engine, self.model,
                                          sample_text(self.args["source"], row["index"]), row, timeout), timeout)
        except asyncio.CancelledError:
            row["error"] = {"type": "cancelled", "message": "load handle closed"}
            raise
        except Exception as exc:
            row["error"] = {"type": type(exc).__name__, "message": str(exc) or type(exc).__name__}
        finally:
            row["end_at"] = asyncio.get_running_loop().time()

    async def run(self):
        try:
            for row in self.requests:
                await self.wait_until(row["scheduled_at"])
                if self.stopped.is_set():
                    row["not_sent_reason"] = "stopped"
                    continue
                self.active = {task for task in self.active if not task.done()}
                if len(self.active) >= self.args["concurrency"]:
                    row["not_sent_reason"] = "concurrency_limit"
                    continue
                self.active.add(asyncio.create_task(self.request(row)))
                await asyncio.sleep(0)
            if self.end_at is not None:
                await self.wait_until(self.end_at)
            self.sending_done = True
            if self.active:
                await asyncio.gather(*self.active)
        finally:
            self.sending_done = True
            self.ended_at = asyncio.get_running_loop().time()

    def status(self):
        now = asyncio.get_running_loop().time()
        sent = [r for r in self.requests if r["sent_at"] is not None]
        pending = [r for r in sent if r["end_at"] is None]
        return {"handle_id": self.handle_id, "now": now, "started_at": self.started_at,
                "end_at": self.end_at, "planned_count": len(self.requests), "sent_count": len(sent),
                "completed_count": len(sent) - len(pending), "inflight": len(pending),
                "oldest_age_seconds": max((now - r["sent_at"] for r in pending), default=0),
                "sending_done": self.sending_done, "finished": self.task.done(),
                "stopped": self.stopped.is_set()}

    async def close(self):
        self.stopped.set()
        self.task.cancel()
        for task in self.active:
            task.cancel()
        await asyncio.gather(self.task, *self.active, return_exceptions=True)


async def stop(args, ctx):
    load = ctx.handles.get(args["handle_id"])
    load.stopped.set()
    return {"handle_id": load.handle_id}


async def status(args, ctx):
    return ctx.handles.get(args["handle_id"]).status()


async def collect(args, ctx):
    load = ctx.handles.get(args["handle_id"])
    await asyncio.shield(load.task)
    result = {"handle_id": load.handle_id, "started_at": load.started_at,
              "end_at": load.end_at, "ended_at": load.ended_at, "planned_count": len(load.requests),
              "sent_count": sum(r["sent_at"] is not None for r in load.requests),
              "stopped": load.stopped.is_set(), "requests": load.requests}
    ctx.handles.remove(load.handle_id)
    return result


def bind(registry, engine):
    async def start(args, ctx):
        model = None
        if engine == "vllm":
            response = await net.http_request(ctx.target, "GET", "/v1/models")
            if response["status_code"] != 200:
                raise ValueError("model discovery did not return HTTP 200")
            entry, = response["body"]["data"]
            model = entry["id"]
        load = Load(ctx.target, engine, model, args)
        try:
            ctx.handles.register(load.handle_id, load, load.close)
        except BaseException:
            await load.close()
            raise
        return {"handle_id": load.handle_id, "started_at": load.started_at,
                "end_at": load.end_at, "planned_count": len(load.requests)}

    for name, handler in (("start", start), ("stop", stop), ("status", status), ("collect", collect)):
        registry.bind("inference.load." + name, handler, implementation_id=engine + ".inference.load." + name)


def declare(registry):
    count = {"type": "integer", "minimum": 0}
    positive = {"type": "integer", "minimum": 1}
    seconds = {"type": "number", "exclusiveMinimum": 0}
    timestamp = {"type": "number", "minimum": 0}
    optional_time = {"type": ["number", "null"], "minimum": 0}
    text = {"type": ["string", "null"]}
    handle = {"type": "string", "minLength": 1}
    flag = {"type": "boolean"}
    start_input = object_schema({"source": {"enum": ["small_text", "long_text", "mixed_text"]},
        "pattern": {"enum": ["burst", "constant_rate"]}, "max_new_tokens": positive,
        "concurrency": positive, "request_count": positive, "duration_seconds": seconds,
        "requests_per_second": seconds, "request_timeout_seconds": seconds},
        ["source", "pattern", "max_new_tokens", "concurrency"])
    start_input["allOf"] = [{"if": {"properties": {"pattern": {"const": "burst"}}},
        "then": {"required": ["request_count"]},
        "else": {"required": ["duration_seconds", "requests_per_second"]}}]
    identity = {"handle_id": handle, "started_at": timestamp, "end_at": optional_time, "planned_count": count}
    registry.declare("inference.load.start", start_input, object_schema(identity),
        "Start an in-memory load activity using a deterministic built-in text source. Burst schedules all "
        "requests at once; constant_rate schedules at absolute times for duration_seconds. Concurrency "
        "exhaustion records an unsent request, never silently delays it. Background consumers read SSE immediately.")
    registry.declare("inference.load.stop", object_schema({"handle_id": handle}),
        object_schema({"handle_id": handle}), "Stop new sends; requests already sent continue to their deadlines.")
    registry.declare("inference.load.status", object_schema({"handle_id": handle}), object_schema({
        **identity, "now": timestamp, "sent_count": count, "completed_count": count, "inflight": count,
        "oldest_age_seconds": timestamp, "sending_done": flag, "finished": flag, "stopped": flag}),
        "Read current counts and age of the oldest sent request without stopping or consuming the load.")
    row = object_schema({"index": count, "scheduled_at": timestamp, "sent_at": optional_time,
        "first_output_at": optional_time, "end_at": optional_time, "budget": positive, "rid": text,
        "status_code": {"type": ["integer", "null"]}, "prompt_tokens": {"type": ["integer", "null"]},
        "completion_tokens": count, "rid_consistent": flag, "done": flag, "ended": flag,
        "finish_type": text, "error": {}, "not_sent_reason": text,
        "output_events": {"type": "array", "items": object_schema({"at": timestamp, "completion_tokens": count})}})
    registry.declare("inference.load.collect", object_schema({"handle_id": handle}), object_schema({
        **identity, "ended_at": timestamp, "sent_count": count, "stopped": flag,
        "requests": {"type": "array", "items": row}}),
        "Wait for the sending interval and all sent requests, each bounded by request_timeout_seconds (default 90). "
        "Return every scheduled request, including unsent entries, protocol facts and client monotonic times; "
        "sent_at is the client request invocation, not a server timestamp. Remove the completed handle.")
