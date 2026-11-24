"""Run the upstream two-wave workload while Environment owns the API server."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

from reliability_harness.environment import Environment


async def run(template, out):
    out.mkdir(parents=True, exist_ok=False)
    env = Environment.from_file(template)
    try:
        target = await env.initialize()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(__file__).with_name("waves.py")),
            target.endpoint + "/v1/chat/completions", str(out / "traffic"))
        if await proc.wait():
            raise RuntimeError("wave client failed")
    finally:
        await env.release()
        (out / "session.json").write_text(json.dumps({
            "deployment": env.deployment, "environment": env.observations}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.template, args.output))
