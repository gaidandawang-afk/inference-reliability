"""Schedule a built case and retain the facts visible at each flow position."""
import asyncio
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from inspect import isawaitable
import json
from uuid import uuid4

from jsonschema import Draft202012Validator, ValidationError
from referencing.exceptions import Unresolvable

from . import evaluation
from .flow import round_sites


class HandleTable:
    """Case-local activities. Failed closures stay registered for the session to retry."""
    def __init__(self):
        self._entries = {}
        self._cancelling = {}

    async def close_all(self):
        errors = []
        if self._cancelling:
            await asyncio.sleep(0)  # Let cooperative cancellation finish.
        for key, task in list(self._cancelling.items()):
            if task.done():
                if not task.cancelled():
                    task.exception()
                del self._cancelling[key]
            else:
                errors.append({"handle_id": key, "code": "handle_close_failed",
                               "message": "timed-out handler has not stopped"})
        for key, (_, close) in reversed(list(self._entries.items())):
            try:
                result = close()
                if isawaitable(result):
                    await result
                del self._entries[key]
            except Exception as exc:
                errors.append({"handle_id": key, "code": "handle_close_failed",
                               "message": str(exc) or type(exc).__name__})
        return errors


class _AttemptHandles:
    def __init__(self, table, deadline):
        self.table = table
        self.active = True
        self.deadline = deadline

    def _check(self):
        if not self.active or (self.deadline is not None and
                               asyncio.get_running_loop().time() >= self.deadline):
            raise RuntimeError("handle access for this attempt has expired")

    def register(self, handle_id, value, close):
        self._check()
        if not isinstance(handle_id, str) or not handle_id or handle_id in self.table._entries:
            raise ValueError(f"invalid or duplicate handle ID {handle_id!r}")
        if not callable(close):
            raise TypeError("handle close must be callable")
        self.table._entries[handle_id] = value, close

    def get(self, handle_id):
        self._check()
        return self.table._entries[handle_id][0]

    def remove(self, handle_id):
        """Forget an activity after the operation has confirmed its closure."""
        self._check()
        del self.table._entries[handle_id]


@dataclass(frozen=True)
class RunContext:
    target: object
    handles: _AttemptHandles


# A round slot can go from absent to reserved, then to an entered inner
# array or a validated output. Independent paths cannot overwrite an output.
_RESERVED, _ENTERED, _OUTPUT = range(3)
_NO_ITEM = object()


class _Scope(Mapping):
    def __init__(self, task_ids, columns):
        self.task_ids = task_ids
        self.columns = columns
        self.facts = {}        # execution_id -> completed TaskRun
        self.current = {}      # task_id -> causally latest execution IDs
        self.retired = set()   # older writes replaced by a visible write
        self.slots = {}        # (round column, iteration tuple) -> (state, value)
        self.item = _NO_ITEM

    def fork(self):
        other = _Scope(self.task_ids, self.columns)
        other.facts = self.facts.copy()
        other.current = self.current.copy()
        other.retired = self.retired.copy()
        other.slots = self.slots.copy()
        other.item = self.item
        return other

    def merge(self, other):
        self.facts.update(other.facts)
        self.retired.update(other.retired)
        for name, ids in other.current.items():
            self.current[name] = self.current.get(name, frozenset()) | ids
        for name, ids in self.current.items():
            self.current[name] = ids - self.retired
        for key, fact in other.slots.items():
            if key not in self.slots or self.slots[key][0] < fact[0]:
                self.slots[key] = fact

    def publish(self, run):
        name, ident = run["task_id"], run["execution_id"]
        self.facts[ident] = run
        self.retired.update(self.current.get(name, ()))
        self.current[name] = frozenset({ident})

    def __iter__(self):
        yield from ("current", "runs", "rounds")
        if self.item is not _NO_ITEM:
            yield "item"

    def __len__(self):
        return 3 if self.item is _NO_ITEM else 4

    def __getitem__(self, key):
        if key == "item" and self.item is not _NO_ITEM:
            return self.item
        if key == "current":
            return {name: self.facts[next(iter(ids))] if len(ids) == 1 else evaluation.AMBIGUOUS
                    for name, ids in self.current.items()}
        if key == "runs":
            runs = {name: [] for name in self.task_ids}
            for run in sorted(self.facts.values(), key=lambda r: r["flow_path"]):
                runs[run["task_id"]].append(run)
            return runs
        if key == "rounds":
            rounds = {col: [] for col in self.columns}
            for (column, indices), (state, value) in sorted(self.slots.items()):
                array = rounds[column]
                for i in indices[:-1]:
                    array = array[i]
                index = indices[-1]
                if len(array) == index:
                    array.append(None)
                array[index] = [] if state == _ENTERED else value
            return rounds
        raise KeyError(key)


def _arguments(value, scope):
    if isinstance(value, dict):
        if "ref" in value:
            return deepcopy(evaluation.lookup(value["ref"], scope))
        return {key: _arguments(item, scope) for key, item in value.items()}
    if isinstance(value, list):
        return [_arguments(item, scope) for item in value]
    return value


def _error(code, exc):
    return {"code": code, "message": str(exc) or type(exc).__name__}


def _output_snapshot(output, schema):
    # A JSON round trip freezes handler-owned containers. It also exposes
    # coercions accepted by json.dumps (tuples, non-string mapping keys).
    saved = json.loads(json.dumps(output, allow_nan=False))
    if saved != output:
        raise ValueError("output contains a non-JSON object key or value")
    Draft202012Validator(schema).validate(saved)
    return saved


class _Executor:
    def __init__(self, plan, bindings, target, handles, run_id):
        self.plan = plan
        self.bindings = bindings
        self.target = target
        self.handles = handles
        self.sites = round_sites(plan["flow"])
        self.error = None
        self.run_id = run_id

    def stop(self, error, **location):
        if self.error is None:
            self.error = {"stage": "execution", **error, **location}

    async def attempt(self, op, arguments, timeout, attempt_id):
        if op.handler is None:
            return None, _error("operation_error", f"no implementation for {op.implementation['id']}")
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        lease = _AttemptHandles(self.handles, deadline)
        ctx = RunContext(self.target, lease)
        finished_at = None

        async def invoke():
            nonlocal finished_at
            try:
                return await op.handler(deepcopy(arguments), ctx)
            finally:
                finished_at = loop.time()
                lease.active = False

        task = asyncio.create_task(invoke())
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout)
        except asyncio.CancelledError:
            lease.active = False
            task.cancel()
            self.handles._cancelling[attempt_id] = task
            raise
        if not done or (deadline is not None and finished_at is not None and finished_at >= deadline):
            lease.active = False
            task.cancel()
            self.handles._cancelling[attempt_id] = task
            return None, _error("timeout", f"attempt exceeded {timeout}s")
        if task.cancelled():
            return None, _error("operation_error", "handler cancelled")
        try:
            value = task.result()
        except Exception as exc:
            return None, _error("operation_error", exc)
        try:
            return _output_snapshot(value, op.output_schema), None
        except (TypeError, ValueError, RecursionError, ValidationError, Unresolvable) as exc:
            return None, _error("invalid_output", exc)

    async def task(self, name, path, site, indices, scope):
        task = self.plan["tasks"][name]
        op = self.bindings[task["operation_id"]]
        ident = uuid4().hex
        run = {"execution_id": ident, "task_id": name, "operation_id": task["operation_id"],
               "implementation": deepcopy(op.implementation), "flow_path": path, "attempts": []}
        try:
            run["arguments"] = {k: _arguments(v, scope) for k, v in task.get("arguments", {}).items()}
            Draft202012Validator(op.input_schema).validate(run["arguments"])
        except evaluation.EvaluationError as exc:
            run["error"] = _error(exc.code, exc)
        except (ValidationError, Unresolvable) as exc:
            run["error"] = _error("invalid_arguments", exc)
        else:
            for number in range(int(task.get("retries", 0)) + 1):
                value, error = await self.attempt(op, run["arguments"], task.get("timeout"),
                                                  f"{ident}.{number}")
                if error is None:
                    run["attempts"].append({"status": "ok"})
                    run["output"] = value
                    if site in self.sites:
                        scope.slots[self.sites[site], indices] = _OUTPUT, value
                    break
                status = "timeout" if error["code"] == "timeout" else "error"
                run["attempts"].append({"status": status, "error": error})
            else:
                run["error"] = error
        scope.publish(run)
        if "error" in run and task.get("on_error", "stop") == "stop":
            self.stop(run["error"], execution_id=ident)

    def condition(self, expr, scope, path):
        try:
            return evaluation.test(expr, scope)
        except evaluation.EvaluationError as exc:
            self.stop(_error("condition_unresolved", exc), flow_path=path)
            return None

    async def parallel(self, branches, path, site, indices, scope):
        # Each branch awaits only its declared predecessors. The enclosing
        # scope stays at block entry until every admitted branch has settled.
        jobs = {}

        async def branch(name, definition):
            local = scope.fork()
            for pred in definition.get("needs", []):
                local.merge(await jobs[pred])
            await self.walk(definition["run"], path + [["parallel", name]],
                            f"{site}/parallel/{name}/run", indices, local)
            return local

        for name, definition in branches.items():
            jobs[name] = asyncio.create_task(branch(name, definition))
        for finished in await asyncio.gather(*jobs.values()):
            scope.merge(finished)

    async def loop(self, kind, spec, path, site, indices, scope):
        items = None
        count = spec.get("count")
        if kind == "for_each":
            pointer = spec["in"]["ref"]
            try:
                items = evaluation.lookup(pointer, scope)
                if not isinstance(items, list):
                    raise evaluation.EvaluationError(f"for_each expects an array at {pointer}")
            except evaluation.EvaluationError as exc:
                self.stop(_error("iteration_unresolved", exc), flow_path=path)
                return
            count = len(items)
        body = f"{site}/{kind}/do"
        columns = [col for leaf, col in self.sites.items() if leaf == body or leaf.startswith(body + "/")]
        if indices:
            for col in columns:
                scope.slots[col, indices] = _ENTERED, None
        outer_current, outer_retired, outer_item = scope.current, scope.retired, scope.item
        iteration = 0
        try:
            while self.error is None and iteration != count:
                scope.current, scope.retired = outer_current.copy(), outer_retired.copy()
                if items is not None:
                    scope.item = items[iteration]
                entered = indices + (iteration,)
                for col in columns:
                    scope.slots[col, entered] = _RESERVED, None
                await self.walk(spec["do"], path + [[kind, iteration]], body, entered, scope)
                iteration += 1
                if "until" in spec and self.error is None:
                    if self.condition(spec["until"], scope, path):
                        break
                    if iteration == spec.get("max"):
                        self.stop(_error("repeat_limit", f"until was false after {iteration} rounds"),
                                  flow_path=path)
                # A synchronous mock can otherwise starve independent branches.
                await asyncio.sleep(0)
        finally:
            scope.current, scope.retired, scope.item = outer_current, outer_retired, outer_item

    async def walk(self, node, path, site, indices, scope):
        if self.error is not None:
            return
        if isinstance(node, str):
            await self.task(node, path, site, indices, scope)
        elif isinstance(node, list):
            for i, child in enumerate(node):
                if self.error is not None:
                    break
                await self.walk(child, path + [["sequence", i]], f"{site}/{i}", indices, scope)
        elif "parallel" in node:
            await self.parallel(node["parallel"], path, site, indices, scope)
        elif "repeat" in node:
            await self.loop("repeat", node["repeat"], path, site, indices, scope)
        elif "for_each" in node:
            await self.loop("for_each", node["for_each"], path, site, indices, scope)
        else:
            selected = self.condition(node["if"], scope, path)
            arm = "then" if selected else "else"
            if selected is not None and arm in node:
                await self.walk(node[arm], path + [["if", arm]], f"{site}/{arm}", indices, scope)

    async def run(self):
        scope = _Scope(self.plan["tasks"].keys(), self.sites.values())
        try:
            await self.walk(self.plan["flow"], [], "/flow", (), scope)
        finally:
            close_errors = await self.handles.close_all()
        record = {"record_version": 1, "run_id": self.run_id, "case_id": self.plan["id"],
                  "criteria": deepcopy(self.plan["criteria"]), "runs": scope["runs"],
                  "rounds": deepcopy(scope["rounds"]), "error": self.error, "criterion_results": {}}
        if "metadata" in self.plan:
            record["metadata"] = deepcopy(self.plan["metadata"])
        if close_errors:
            record["handle_errors"] = close_errors
            if self.error is None:
                record["error"] = {"stage": "execution", "code": "handle_close_failed",
                                   "message": close_errors[0]["message"]}
        return record


async def execute(plan, bindings, target, *, handles=None, run_id=None):
    """Execute an already validated plan. A session can retain its HandleTable."""
    table = handles if handles is not None else HandleTable()
    return await _Executor(plan, bindings, target, table, run_id or uuid4().hex).run()
