"""Run the packaged C3-04 case, recording the response bytes read by its HTTP client."""
import argparse
from contextlib import asynccontextmanager
import itertools
import json
from pathlib import Path

import httpx
from reliability_benchmark.cli import main as benchmark
from reliability_harness import net


class Capture(httpx.AsyncByteStream):
    def __init__(self, stream, sink):
        self.stream = stream
        self.sink = sink

    async def __aiter__(self):
        async for chunk in self.stream:
            self.sink.write(chunk)
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    raw = args.output / "http"
    raw.mkdir(parents=True, exist_ok=False)
    sequence = itertools.count(1)
    open_response = net.open_response

    @asynccontextmanager
    async def capture(target, method, path, *body, **kwargs):
        async with open_response(target, method, path, *body, **kwargs) as response:
            if path not in ("/v1/models", "/v1/completions"):
                yield response
                return
            prefix = raw / f"{next(sequence):02d}"
            prefix.with_suffix(".json").write_text(json.dumps({
                "method": method, "path": path,
                "body": json.loads(response.request.content) if response.request.content else None,
                "status": response.status_code, "headers": dict(response.headers)}, indent=2))
            with prefix.with_suffix(".body").open("wb") as sink:
                response.stream = Capture(response.stream, sink)
                yield response

    net.open_response = capture
    try:
        if args.rounds < 1:
            parser.error("--rounds must be positive")
        for i in range(1, args.rounds + 1):
            dest = args.output / f"round-{i:02d}"
            status = benchmark(["run", "c3-04-close-one-connection", "--template", str(args.template),
                                "--output-dir", str(dest)])
            if status:
                return status
            score = json.loads((dest / "score.json").read_text())
            if score["passed"] != 1:
                break
        return 0
    finally:
        net.open_response = open_response


if __name__ == "__main__":
    raise SystemExit(main())
