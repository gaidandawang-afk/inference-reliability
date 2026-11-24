"""vLLM streaming completions with server-issued IDs and cumulative token usage."""
from contextlib import AsyncExitStack
import json

import httpx

from . import net, streaming


class CompletionStream(streaming.GenerationStream):
    async def _event(self):
        try:
            return await super()._event()
        except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
            # Headers and prior events were observed before the peer dropped the body.
            self.error = {"type": type(exc).__name__, "message": str(exc)}
            return None

    def consume(self, event):
        self.rid_consistent &= event.get("id") == self.rid
        self.update_tokens(event["usage"]["completion_tokens"])
        for choice in event["choices"]:
            if choice["index"] != 0:
                raise ValueError("unexpected choice index in single-completion stream")
            self.nonempty_text |= bool(choice.get("text"))
            if choice.get("finish_reason") is not None:
                self.terminal = event
                self.finish_type = choice["finish_reason"]


async def start(args, ctx):
    if "dp_rank" in args:
        raise ValueError("the vLLM completions endpoint does not support dp_rank routing")
    models = await net.http_request(ctx.target, "GET", "/v1/models")
    if models["status_code"] != 200:
        raise ValueError(f"vLLM model discovery returned HTTP {models['status_code']}")
    model, = models["body"]["data"]
    budget = args["max_new_tokens"]
    body = {"model": model["id"], "prompt": args["text"], "max_tokens": budget,
            "temperature": 0, "ignore_eos": args.get("ignore_eos", True), "stream": True,
            "stream_options": {"include_usage": True, "continuous_usage_stats": True}}
    connection = AsyncExitStack()
    try:
        response = await connection.enter_async_context(net.open_response(
            ctx.target, "POST", "/v1/completions", body, timeout=httpx.Timeout(90, connect=10)))
        media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        result = {"status_code": response.status_code, "content_type": media,
                  "rid": None, "handle_id": None, "error_body": None}
        if response.status_code != 200 or media != "text/event-stream":
            result["error_body"] = (await response.aread()).decode(errors="replace")
            await connection.aclose()
            return result
        stream = CompletionStream(connection, response, None, budget)
        first = await stream._event()
        if first is None or first == "[DONE]":
            result["error_body"] = (stream.error or {}).get("message", "stream ended before first request ID")
            await stream.close()
            return result
        event = json.loads(first)
        if not isinstance(event.get("id"), str) or not event["id"]:
            raise ValueError(f"vLLM did not return a request ID: {first}")
        stream.rid = event["id"]
        stream.consume(event)
        stream.events = 1
        ctx.handles.register(stream.rid, stream, stream.close)
        return {**result, "rid": stream.rid, "handle_id": stream.rid}
    except BaseException:
        await connection.aclose()
        raise


def register(registry):
    from . import load
    load.bind(registry, "vllm")
    from .observability import bind_metrics
    bind_metrics(registry, "vllm")
    for name, handler in (("start", start), ("await_tokens", streaming.await_tokens),
                          ("collect", streaming.collect), ("close", streaming.close)):
        registry.bind("stream." + name, handler, implementation_id="vllm.stream." + name)
