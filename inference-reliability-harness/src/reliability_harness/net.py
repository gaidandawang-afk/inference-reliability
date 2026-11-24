"""HTTP operations on the current service endpoint."""
from contextlib import asynccontextmanager
import json
import math
import posixpath
import re

import httpx

from .operations import object_schema


# JSON Schema searches for a match. Require the true end, including after a final newline.
_END = r"(?![\s\S])"
_METHOD = r"^[!#$%&'*+.^_`|~0-9a-zA-Z-]+" + _END
PATH_PATTERN = r"^/(?!/)[^\\#\s\x00-\x1f\x7f]*" + _END
_NO_BODY = object()


@asynccontextmanager
async def open_response(target, method, path, body=_NO_BODY, *, timeout=60):
    if not re.fullmatch(_METHOD, method):
        raise ValueError("method must be an HTTP method token")
    if not re.fullmatch(PATH_PATTERN, path):
        raise ValueError("path must start with a single / and specify a path on the target endpoint")
    url = httpx.URL(target.endpoint.rstrip("/") + path)
    prefix = posixpath.normpath(httpx.URL(target.endpoint).path).rstrip("/")
    requested = posixpath.normpath(url.path.replace("\\", "/"))
    if prefix and requested != prefix and not requested.startswith(prefix + "/"):
        raise ValueError("path escapes the target endpoint prefix")
    verified = False

    async def verify_peer(event, info):
        nonlocal verified
        if event == "connection.connect_tcp.complete":
            stream = info["return_value"]
            try:
                verified = await target.scope("owns_connection", server=stream.get_extra_info("server_addr"),
                                              client=stream.get_extra_info("client_addr"))
                if not verified:
                    raise RuntimeError(f"{target.endpoint} listener does not belong to service group {target.pgid}")
            except BaseException:
                await stream.aclose()
                raise
        elif event.endswith("send_request_headers.started") and not verified:
            raise RuntimeError(f"could not verify the TCP connection to {target.endpoint}")

    extensions = {"trace": verify_peer} if target.pgid is not None else {}
    options = {}
    if body is not _NO_BODY:
        options = {"content": json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                   "headers": {"Content-Type": "application/json"}}
    async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
        async with client.stream(method, url, extensions=extensions, **options) as response:
            if target.pgid is not None and not verified:
                raise RuntimeError(f"could not verify the TCP connection to {target.endpoint}")
            yield response


def _finite_float(raw):
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("response number exceeds the finite JSON range")
    return number


async def http_request(target, method, path, body=_NO_BODY, *, timeout=60):
    async with open_response(target, method, path, body, timeout=timeout) as response:
        await response.aread()
        try:
            decoded = response.json(parse_float=_finite_float, parse_constant=_finite_float) if response.content else None
        except (ValueError, UnicodeDecodeError):
            decoded = response.text
        return {"status_code": response.status_code, "body": decoded}


async def _request(args, ctx):
    return await http_request(ctx.target, **args)


def register(registry):
    registry.add("harness.net.http_request", object_schema({
        "method": {"type": "string", "pattern": _METHOD},
        "path": {"type": "string", "pattern": PATH_PATTERN}, "body": {},
    }, ["method", "path"]), object_schema({"status_code": {"type": "integer"}, "body": {}}),
        "Send one request to the current endpoint and read the full response, including HTTP errors. "
        "Return JSON, text, or null for an empty body.", _request)
