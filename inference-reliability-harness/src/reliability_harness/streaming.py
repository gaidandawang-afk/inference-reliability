"""Open, observe and close SGLang generation streams through the public client APIs."""
import asyncio
from contextlib import AsyncExitStack
import json
from uuid import uuid4

import httpx

from . import net


class GenerationStream:
    def __init__(self, connection, response, rid, budget):
        self.connection = connection
        self.rid = rid
        self.budget = budget
        self.lines = response.aiter_lines()
        self.lock = asyncio.Lock()
        self.done = False
        self.ended = False
        self.rid_consistent = True
        self.tokens = 0
        self.events = 0
        self.nonempty_text = False
        self.terminal = None
        self.finish_type = None
        self.dp_rank = None
        self.terminal_output_ids = None
        self.error = None

    async def close(self):
        try:
            await self.lines.aclose()
        finally:
            await self.connection.aclose()

    async def _event(self):
        data = []
        async for line in self.lines:
            if line == "":
                if data:
                    return "\n".join(data)
            elif line == "data" or line.startswith("data:"):
                data.append(line.partition(":")[2].removeprefix(" "))
        return None

    def consume(self, event):
        meta = event["meta_info"]
        self.dp_rank = meta.get("dp_rank")
        self.rid_consistent &= meta.get("id") == self.rid
        self.update_tokens(meta.get("completion_tokens"))
        self.nonempty_text |= bool(event.get("text"))
        reason = meta.get("finish_reason")
        if reason is not None:
            self.terminal = meta
            self.finish_type = reason.get("type") if isinstance(reason, dict) else None
            self.terminal_output_ids = event.get("output_ids")

    def update_tokens(self, tokens):
        if type(tokens) is not int or not self.tokens <= tokens <= self.budget:
            raise ValueError(f"invalid completion_tokens {tokens!r} for request {self.rid}")
        self.tokens = tokens

    async def observe(self, threshold=None):
        async with self.lock:
            while not self.ended:
                if threshold is not None and (self.tokens >= threshold or self.terminal is not None):
                    break
                data = await self._event()
                if data is None or data == "[DONE]":
                    self.done = data == "[DONE]"
                    self.ended = True
                    break
                event = json.loads(data)
                self.events += 1
                if "error" in event:
                    self.error = event["error"]
                    continue
                self.consume(event)
            return {
                "rid": self.rid, "rid_consistent": self.rid_consistent,
                "completion_tokens": self.tokens, "events": self.events,
                "nonempty_text": self.nonempty_text, "done": self.done, "ended": self.ended,
                "finish_type": self.finish_type,
                "terminal_meta": self.terminal, "error": self.error,
                "dp_rank": self.dp_rank, "terminal_output_ids": self.terminal_output_ids,
            }


async def start(args, ctx):
    rid = uuid4().hex
    budget = int(args["max_new_tokens"])
    body = {"rid": rid, "text": args["text"], "stream": True, "sampling_params": {
        "temperature": 0, "max_new_tokens": budget, "ignore_eos": args.get("ignore_eos", True),
    }}
    if "dp_rank" in args:
        body["routed_dp_rank"] = int(args["dp_rank"])
    connection = AsyncExitStack()
    try:
        response = await connection.enter_async_context(net.open_response(
            ctx.target, "POST", "/generate", body, timeout=httpx.Timeout(90, connect=10)))
        status = response.status_code
        media_type = response.headers.get("content-type", "").partition(";")[0].lower()
        if status != 200 or media_type != "text/event-stream":
            message = (await response.aread()).decode(errors="replace")
            await connection.aclose()
            return {"rid": rid, "status_code": status, "handle_id": None,
                    "content_type": media_type, "error_body": message}
        stream = GenerationStream(connection, response, rid, budget)
        ctx.handles.register(rid, stream, stream.close)
        return {"rid": rid, "status_code": status, "handle_id": rid, "content_type": media_type,
                "error_body": None}
    except BaseException:
        await connection.aclose()
        raise


async def await_tokens(args, ctx):
    return await ctx.handles.get(args["handle_id"]).observe(args["min_tokens"])


async def collect(args, ctx):
    key = args["handle_id"]
    result = await ctx.handles.get(key).observe()
    await close(args, ctx)
    return result


async def close(args, ctx):
    key = args["handle_id"]
    await ctx.handles.get(key).close()
    ctx.handles.remove(key)
    return {"handle_id": key}


async def abort(args, ctx):
    return await net.http_request(ctx.target, "POST", "/abort_request", {"rid": args["rid"], "abort_all": False})


def register(registry):
    for name, handler in (("stream.start", start), ("stream.await_tokens", await_tokens),
                          ("stream.collect", collect), ("stream.close", close), ("stream.abort", abort)):
        registry.bind(name, handler, implementation_id="sglang." + name)
