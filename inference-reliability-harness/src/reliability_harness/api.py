"""Synchronous session API over a session-owned event loop."""
import asyncio
from copy import deepcopy
from importlib.metadata import entry_points
from threading import Condition, Lock
from uuid import uuid4

from . import evaluation, execution, planning
from .environment import Environment
from .formats import DocumentError, diagnostic
from .operations import Registry, register_kernel


def default_registry(adapter="linux", *, operation_adapter="sglang"):
    if adapter != "linux":
        raise ValueError(f"unknown environment adapter {adapter!r}")
    from . import engine_operations, net, observability, resource_control, sglang

    registry = Registry(operation_adapter)
    register_kernel(registry)
    net.register(registry)
    observability.register(registry)
    resource_control.register(registry)
    engine_operations.declare(registry)
    for provider in entry_points(group="reliability_harness.operations"):
        try:
            provider.load()(registry)
        except Exception as exc:
            raise ValueError(f"cannot register operations from {provider.name!r}: {exc}") from exc
    if operation_adapter == "sglang":
        sglang.register(registry)
    elif operation_adapter == "vllm":
        from . import vllm
        vllm.register(registry)
    elif operation_adapter != "http":
        plugins = list(entry_points(group="reliability_harness.adapters", name=operation_adapter))
        if len(plugins) != 1:
            raise ValueError(f"operation_adapter {operation_adapter!r}: expected one installed adapter, found {len(plugins)}")
        try:
            plugins[0].load()(registry)
        except Exception as exc:
            raise ValueError(f"cannot register operation_adapter {operation_adapter!r}: {exc}") from exc
    registry.freeze()
    return registry


def _early_record(run_id, stage, exc, plan=None):
    record = {
        "record_version": 1, "run_id": run_id, "case_id": plan["id"] if plan else None,
        "criteria": plan["criteria"] if plan else None, "rounds": {}, "runs": {},
        "error": {"stage": stage, "code": f"{stage}_error", "message": diagnostic(exc)},
        "criterion_results": {},
    }
    if plan is not None and "metadata" in plan:
        record["metadata"] = deepcopy(plan["metadata"])
    return record


class Harness:
    def __init__(self, environment, registry):
        self.environment = environment
        self.registry = registry
        self.release_result = None
        self._loop = asyncio.new_event_loop()
        self._target_lock = Lock()
        self._gate = Condition()
        self._accepted = 0
        self._closing = False
        self._closed = False
        self._handles = execution.HandleTable()
        self._retry_handles = False
        try:
            self._loop.run_until_complete(environment.initialize())
            # Only this session knows whether a case has consumed its initial target.
            self._first_ensure = getattr(environment, "_ensure_first_case", None)
        except BaseException:
            self._close_loop()
            raise

    def _close_loop(self):
        try:
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
        finally:
            self._loop.close()

    @classmethod
    def start(cls, engine_template=None):
        env = Environment.from_file(engine_template)
        return cls(env, default_registry(operation_adapter=env.operation_adapter))

    def _finish_clients(self):
        if self._retry_handles:
            errors = self._loop.run_until_complete(self._handles.close_all())
            if errors:
                raise RuntimeError(f"clients still active: {errors}")
            self._retry_handles = False

    def run(self, case_yaml):
        with self._gate:
            if self._closing:
                raise RuntimeError("Harness session is closed")
            self._accepted += 1
        try:
            run_id = str(uuid4())
            try:
                plan, bindings = planning.build(case_yaml, self.registry)
            except DocumentError as exc:
                return self._result(_early_record(run_id, "planning", exc))
            return self._run_plan(plan, bindings, run_id)
        finally:
            with self._gate:
                self._accepted -= 1
                self._gate.notify_all()

    def _run_plan(self, plan, bindings, run_id):
        with self._target_lock:
            try:
                self._finish_clients()
                ensure = self._first_ensure or self.environment.ensure
                self._first_ensure = None
                target = self._loop.run_until_complete(ensure(plan["engine_policy"]))
            except Exception as exc:
                return self._result(_early_record(run_id, "environment", exc, plan))
            self._handles = execution.HandleTable()
            self._retry_handles = True
            record = self._loop.run_until_complete(execution.execute(
                plan, bindings, target, handles=self._handles, run_id=run_id))
            self._retry_handles = bool(record.get("handle_errors"))
        return self._result(record)

    def _result(self, record):
        deployment = getattr(self.environment, "deployment", None)
        if deployment is not None:
            record["deployment"] = dict(deployment)
        return {"record": record, "verdict": evaluation.evaluate(record["criteria"], record)}

    def close(self):
        with self._gate:
            self._closing = True
            self._gate.wait_for(lambda: self._accepted == 0)
        with self._target_lock:
            if self._closed:
                return
            # If cleanup fails, keep the loop/resources for a subsequent close.
            self._finish_clients()
            self.release_result = self._loop.run_until_complete(self.environment.release())
            self._close_loop()
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
