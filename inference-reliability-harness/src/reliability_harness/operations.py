"""Public definitions and bindings for fixed-behaviour operations."""
import asyncio
import time
from itertools import islice
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from jsonschema import Draft202012Validator


@dataclass(frozen=True)
class Operation:
    operation_id: str
    input_schema: dict
    output_schema: dict
    completion: str
    handler: Callable[..., Awaitable] | None
    implementation: dict


class Registry:
    def __init__(self, adapter=""):
        self._operations = {}
        self._frozen = False
        self._adapter = adapter

    def add(self, operation_id, input_schema, output_schema, completion, handler,
            *, implementation_id=None, kind="real"):
        if not callable(handler) or kind not in {"real", "mock"}:
            raise ValueError(f"invalid implementation for {operation_id!r}")
        self._define(operation_id, input_schema, output_schema, completion, handler,
                     {"id": implementation_id or operation_id, "kind": kind})

    def declare(self, operation_id, input_schema, output_schema, completion):
        """Publish the contract before selecting the deployment's implementation."""
        name = f"{self._adapter}.{operation_id}" if self._adapter else operation_id
        self._define(operation_id, input_schema, output_schema, completion, None,
                     {"id": name, "kind": "unavailable"})

    def _define(self, operation_id, input_schema, output_schema, completion, handler, implementation):
        if self._frozen:
            raise ValueError("the session registry is frozen")
        if operation_id in self._operations:
            raise ValueError(f"duplicate operation {operation_id!r}")
        if not operation_id or not completion:
            raise ValueError(f"invalid definition for {operation_id!r}")
        for schema in (input_schema, output_schema):
            Draft202012Validator.check_schema(schema)
        self._operations[operation_id] = Operation(
            operation_id, deepcopy(input_schema), deepcopy(output_schema), completion, handler, implementation)

    def bind(self, operation_id, handler, *, implementation_id, kind="real"):
        if self._frozen:
            raise ValueError("the session registry is frozen")
        if not callable(handler) or not implementation_id or kind not in {"real", "mock"}:
            raise ValueError(f"invalid implementation for {operation_id!r}")
        operation = self.resolve(operation_id)
        if operation.handler is not None:
            raise ValueError(f"operation {operation_id!r} already has an implementation")
        self._operations[operation_id] = replace(operation, handler=handler,
                                                 implementation={"id": implementation_id, "kind": kind})

    def freeze(self):
        self._frozen = True

    def resolve(self, operation_id):
        try:
            op = self._operations[operation_id]
        except KeyError:
            raise ValueError(f"unknown operation {operation_id!r}") from None
        return replace(op, input_schema=deepcopy(op.input_schema), output_schema=deepcopy(op.output_schema),
                       implementation=op.implementation.copy())

    def definitions(self):
        return [{key: deepcopy(getattr(op, key)) for key in
                 ("operation_id", "input_schema", "output_schema", "completion", "implementation")}
                for op in self._operations.values()]


def object_schema(properties, required=None):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            "required": list(properties) if required is None else list(required)}


async def _value(args, ctx):
    return args["value"]


async def _sleep(args, ctx):
    await asyncio.sleep(args["seconds"])
    return None


async def _clock(args, ctx):
    return {"monotonic_seconds": time.monotonic()}


async def _transform(args, ctx):
    from .evaluation import compile_filter
    values = list(islice(compile_filter(args["jq"]).input_value(args["value"]), 2))
    if len(values) != 1:
        raise ValueError("transform must produce exactly one JSON value")
    return values[0]


def register_kernel(registry):
    registry.add("kernel.transform", object_schema({"value": {}, "jq": {"type": "string", "minLength": 1}}),
                 {}, "Apply a deterministic jq expression to value and return exactly one JSON value. "
                 "No target access or scoring policy.", _transform)
    registry.add("kernel.clock", object_schema({}),
                 object_schema({"monotonic_seconds": {"type": "number", "minimum": 0}}),
                 "Read the Harness process monotonic clock once; differences measure elapsed seconds.", _clock)
    registry.add("kernel.value", object_schema({"value": {}}), {},
                 "Return the supplied JSON value.", _value)
    registry.add("kernel.sleep", object_schema({"seconds": {"type": "number", "minimum": 0}}),
                 {"type": "null"}, "Return after the requested number of seconds.", _sleep)
