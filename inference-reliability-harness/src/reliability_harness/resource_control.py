"""Read and temporarily constrain resources owned by the current target."""
import asyncio
from copy import deepcopy
from uuid import uuid4

from .operations import object_schema


async def _settle(coroutine):
    """Cancellation must not let restoration overtake an in-flight mutation."""
    task = asyncio.create_task(coroutine)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


class _Lease:
    def __init__(self, controller, before):
        self.controller = controller
        self.before = deepcopy(before)
        self.lock = asyncio.Lock()
        self.closed = False
        self.result = None

    async def apply(self, value):
        async with self.lock:
            if self.closed:
                raise RuntimeError("resource handle has already been restored")
            return await _settle(self.controller.apply(value, deepcopy(self.before)))

    async def _restore(self):
        # A failed observation must not prevent the attempt to undo a limit.
        try:
            before = await self.controller.read()
        finally:
            after = await self.controller.restore(deepcopy(self.before))
        self.result = {"resource": self.before["resource"], "restored": True,
                       "before": before, "after": after}
        self.closed = True
        return deepcopy(self.result)

    async def close(self):
        async with self.lock:
            if self.closed:
                return deepcopy(self.result)
            return await _settle(self._restore())


def _controller(args, ctx):
    from ._resource_backend import ResourceController

    selector = {key: deepcopy(value) for key, value in args.items() if key != "value"}
    if selector["resource"] == "network_rate":
        selector.setdefault("interface", "eth0")
    return ResourceController(ctx.target, selector), selector


async def read(args, ctx):
    controller, _ = _controller(args, ctx)
    return await controller.read()


async def limit(args, ctx):
    controller, selector = _controller(args, ctx)
    before = await controller.read()
    lease = _Lease(controller, before)
    handle_id = uuid4().hex
    ctx.handles.register(handle_id, lease, lease.close)
    try:
        after = await lease.apply(args["value"])
    except BaseException:
        await lease.close()
        raise
    return {"handle_id": handle_id, "resource": selector["resource"],
            "before": before, "after": after, "requested": {**selector, "value": args["value"]}}


async def restore(args, ctx):
    lease = ctx.handles.get(args["handle_id"])
    if not isinstance(lease, _Lease):
        raise ValueError("handle does not own a resource limit")
    result = await lease.close()
    ctx.handles.remove(args["handle_id"])
    return result


def _input_schema(*, mutation):
    properties = {
        "resource": {"enum": ["cpu", "memory_high", "gpu_clock", "network_rate"]},
        "exclusive": {"const": True},
        "gpu_ids": {"type": "array", "minItems": 1 if mutation else 0, "uniqueItems": True,
                    "items": {"type": "string", "minLength": 1}},
        "interface": {"type": "string", "minLength": 1, "default": "eth0"},
        "restore_clock": {"oneOf": [{"const": "default"}, {"type": "integer", "minimum": 1}]},
    }
    required = ["resource", "exclusive"]
    if mutation:
        properties["value"] = {"type": "number", "exclusiveMinimum": 0}
        required.append("value")
    schema = object_schema(properties, required)
    schema["allOf"] = [
        {"if": {"properties": {"resource": {"const": "gpu_clock"}}},
         "then": {"required": ["gpu_ids", "restore_clock"] if mutation else []},
         "else": {"not": {"anyOf": [{"required": ["gpu_ids"]}, {"required": ["restore_clock"]}]}}},
        {"if": {"properties": {"resource": {"const": "network_rate"}}},
         "else": {"not": {"required": ["interface"]}}},
    ]
    return schema


def register(registry):
    resource = {"enum": ["cpu", "memory_high", "gpu_clock", "network_rate"]}
    details = {"type": "object"}
    settings = {"type": "object", "properties": {
        "value": {"type": ["number", "null"]}, "raw": {}}, "required": ["value", "raw"]}
    snapshot = object_schema({"resource": resource, "scope": details, "settings": settings,
        "metrics": details, "devices": {"type": "array", "items": details},
        "processes": {"type": "array", "items": details},
        "monotonic_seconds": {"type": "number", "minimum": 0}})
    handle = {"type": "string", "minLength": 1}
    registry.add("harness.resource.read", _input_schema(mutation=False), snapshot,
        "Read current settings and structured observations for an exclusively owned target resource. "
        "For gpu_clock, omitted or empty gpu_ids discovers the managed leader's explicit visible GPU selection; "
        "network_rate defaults to interface eth0. No handle is created. "
        "A GPU's observed clock does not identify its previous locking policy.", read)
    registry.add("harness.resource.limit", _input_schema(mutation=True), object_schema({
        "handle_id": handle, "resource": resource, "before": snapshot, "after": snapshot,
        "requested": _input_schema(mutation=True)}),
        "Read original settings, register automatic restoration, apply a positive value, and return its "
        "observed settings. Units: CPU cores, host memory bytes, GPU MHz, or network bits/second. "
        "gpu_clock requires an explicit restore_clock: default or a positive integer MHz; its declared "
        "restoration policy is recorded in the snapshot. Cancellation waits for mutation completion before "
        "restoring. Failed restoration remains registered for session cleanup to retry.", limit)
    registry.add("harness.resource.restore", object_schema({"handle_id": handle}), object_schema({
        "resource": resource, "restored": {"const": True}, "before": snapshot, "after": snapshot}),
        "Read settings under the limit and restore the original settings or declared GPU clock policy. "
        "Return the before/after observations and remove the handle only after successful restoration; "
        "failed restoration remains registered for cleanup to retry.", restore)
