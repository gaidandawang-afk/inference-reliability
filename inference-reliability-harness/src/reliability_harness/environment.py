"""Own an engine process group on Linux, optionally inside a borrowed container."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from jsonschema import Draft202012Validator

from . import net
from .formats import read_yaml
from .operations import object_schema


DEFAULT_TEMPLATE = Path("templates/sglang/local/default.yaml")


def default_template_path():
    package = Path(__file__).resolve().parent
    bundled = package / DEFAULT_TEMPLATE
    return bundled if bundled.is_file() else package.parents[1] / "deploy" / DEFAULT_TEMPLATE


_TEXT = {"type": "string", "minLength": 1}
_TEMPLATE = Draft202012Validator(object_schema({
    "adapter": {"const": "linux"},
    "operation_adapter": _TEXT,
    "launch": object_schema({
        "endpoint": _TEXT, "container": _TEXT, "cwd": _TEXT,
        "git_commit": {"type": "string", "pattern": "^[0-9a-f]{40}$", "maxLength": 40},
        "argv": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "env": {"type": "object", "additionalProperties": {"type": "string"}},
    }, ["endpoint"]),
    "ready": object_schema({
        "path": {"type": "string", "pattern": net.PATH_PATTERN},
        "status_code": {"type": "integer", "minimum": 100, "maximum": 599},
        "timeout": {"type": "number", "exclusiveMinimum": 0},
    }, ["path"]),
}, ["adapter", "launch", "ready"]))


async def _command(argv, data=None):
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE if data else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await proc.communicate(data)
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError(err.decode(errors="replace").strip() or f"{argv[0]} exited {proc.returncode}")
    return out


@dataclass
class Target:
    endpoint: str
    container: str | None = None
    pgid: int | None = None
    token: str = ""

    async def scope(self, action, **fields):
        if action != "spawn" and self.pgid is None:
            raise ValueError("this target has no harness-owned process group")
        args = json.dumps({"pgid": self.pgid, "token": self.token, **fields})
        command = (["docker", "exec", "-i", self.container, "python3"]
                   if self.container else [sys.executable])
        source = Path(__file__).with_name("_linux_scope.py").read_bytes()
        return json.loads(await _command([*command, "-", action, args], source))


class Environment:
    @classmethod
    def from_file(cls, path=None):
        path = (default_template_path() if path is None else Path(path)).resolve()
        content = path.read_bytes()
        template, _ = read_yaml(path, content=content)
        try:
            env = cls(template)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from None
        env.deployment = {"template": str(path), "sha256": sha256(content).hexdigest()}
        if "git_commit" in env.launch:
            env.deployment["git_commit"] = env.launch["git_commit"]
        return env

    def __init__(self, template):
        error = next(_TEMPLATE.iter_errors(template), None)
        if error is not None:
            path = ".".join(["engine_template", *map(str, error.absolute_path)])
            raise ValueError(f"{path}: {error.message}")
        self.deployment = None
        self.operation_adapter = template.get("operation_adapter", "sglang")
        self.launch = template["launch"]
        if "git_commit" in self.launch:
            if not {"cwd", "argv"} <= self.launch.keys():
                raise ValueError("launch.git_commit requires launch.cwd and launch.argv")
            commit = self.launch["git_commit"]
            def expand(value):
                return value.replace("{git_commit}", commit)
            self.launch = {**self.launch, "cwd": expand(self.launch["cwd"]),
                           "argv": [expand(arg) for arg in self.launch["argv"]],
                           "env": {k: expand(v) for k, v in self.launch.get("env", {}).items()}}
        self.ready = template["ready"]
        url = urlsplit(self.launch["endpoint"])
        if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
            raise ValueError("engine_template.launch.endpoint must be an absolute HTTP(S) service URL")
        if "{container_ip}" in self.launch["endpoint"] and "container" not in self.launch:
            raise ValueError("engine_template.launch.endpoint uses {container_ip} without launch.container")
        try:
            self.port = url.port or (443 if url.scheme == "https" else 80)
        except ValueError as exc:
            raise ValueError(f"engine_template.launch.endpoint: {exc}") from exc
        self.target = None
        self.owned = None
        self.observations = []
        self._replace_before_case = False

    async def initialize(self):
        if self.target is not None or self.owned is not None:
            raise RuntimeError("environment already initialized")
        target = await self._start()
        self._replace_before_case = False
        return target

    async def _start(self):
        container = self.launch.get("container")
        endpoint = self.launch["endpoint"]
        if container:
            info, = json.loads(await _command(["docker", "inspect", container]))
            if not info["State"]["Running"]:
                raise RuntimeError(f"borrowed container {container} is stopped")
            container = info["Id"]
            if "{container_ip}" in endpoint:
                ips = [n["IPAddress"] for n in info["NetworkSettings"]["Networks"].values() if n["IPAddress"]]
                if len(ips) != 1:
                    raise ValueError("set launch.endpoint explicitly for this container network configuration")
                endpoint = endpoint.replace("{container_ip}", ips[0])
        target = Target(endpoint, container, token=uuid4().hex)
        if "argv" in self.launch:
            spawned = await target.scope(
                "spawn", argv=self.launch["argv"], env=self.launch.get("env", {}),
                cwd=self.launch.get("cwd"), port=self.port, git_commit=self.launch.get("git_commit"),
            )
            target.pgid = spawned["pgid"]
            self.owned = target
            self.observations.append({"event": "start", "container": container, "endpoint": endpoint,
                                      **spawned})
        try:
            await self._wait_ready(target)
        except BaseException:
            await self.release()
            raise
        self.target = target
        self.observations.append({"event": "ready", "pgid": target.pgid, "endpoint": endpoint})
        return target

    async def _wait_ready(self, target):
        deadline = time.monotonic() + self.ready.get("timeout", 180)
        expected = self.ready.get("status_code", 200)
        last = None
        while time.monotonic() < deadline:
            if target.pgid is not None and not await target.scope("members"):
                raise RuntimeError(f"service group {target.pgid} exited before ready: {last}")
            try:
                status = (await net.http_request(target, "GET", self.ready["path"], timeout=3))["status_code"]
                if status == expected:
                    return
                last = status
            except httpx.TransportError as error:
                last = str(error)
            await asyncio.sleep(1)
        raise TimeoutError(f"{target.endpoint}{self.ready['path']} did not return {expected}: {last}")

    def _ensure_first_case(self, policy):
        return self.ensure(policy, freshly_initialized=True)

    async def ensure(self, policy, *, freshly_initialized=False):
        if policy not in ("require_ready", "restart", "isolated"):
            raise ValueError(f"unknown engine_policy {policy!r}")
        fresh = policy in ("restart", "isolated")
        if fresh and "argv" not in self.launch:
            raise ValueError(f"{policy} requires a managed launch.argv")
        if fresh and not freshly_initialized:
            self._replace_before_case = True
        if self._replace_before_case:
            # Keep replacement pending if release or startup fails. The next
            # case must finish releasing our old group before acquiring one.
            await self.release()
            await self._start()
        elif self.target is None:
            raise ValueError(f"cannot apply {policy} without a published target")
        else:
            await self._wait_ready(self.target)
        self._replace_before_case = policy == "isolated"
        return self.target

    async def release(self):
        self.target = None
        target = self.owned
        if target is None:
            return
        for sig, seconds in (("SIGTERM", 12), ("SIGKILL", 8)):
            stopped = await target.scope("stop", signal=sig)
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                # An exiting process can lose its environment before its PID
                # disappears. Completion depends only on the group being empty.
                if not await target.scope("group_alive"):
                    self.owned = None
                    result = {"event": "release", "pgid": target.pgid, "remaining": 0,
                              "container": target.container}
                    if target.container:
                        info, = json.loads(await _command(["docker", "inspect", target.container]))
                        result["borrowed_container_running"] = info["State"]["Running"]
                    self.observations.append(result)
                    return result
                await asyncio.sleep(0.25)
        if stopped["signal"] is None:
            raise RuntimeError(f"live process group {target.pgid} could not be verified as belonging to this target")
        raise RuntimeError(f"service group {target.pgid} did not exit")
