"""Compile a case and bind every declared task before touching the target."""
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter

from jsonschema import Draft202012Validator
from jsonschema.validators import extend
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

from .evaluation import compile_filter
from .flow import round_sites
from .formats import DocumentError, pointer, read_yaml, validators


def _references(value, at=()):
    if isinstance(value, dict):
        if set(value) == {"ref"}:
            yield at, value["ref"]
        else:
            for key, child in value.items():
                yield from _references(child, (*at, key))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _references(child, (*at, i))


def _jq_filters(expression, path):
    if not isinstance(expression, dict):
        return
    key, value = next(iter(expression.items()))
    if key == "jq":
        yield (*path, key), value
    elif key == "not":
        yield from _jq_filters(value, (*path, key))
    elif key in ("and", "or"):
        for index, child in enumerate(value):
            yield from _jq_filters(child, (*path, key, index))


def _argument_errors(schema, args, references):
    if not references:
        return Draft202012Validator(schema).iter_errors(args)
    # A referenced value is unknown. Enclosing containers still have known
    # keys, lengths and literal children. Keep the schema resolver in charge
    # of traversal, including local $refs, allOf and patternProperties.
    unknown = set()
    partial = {id(args)}
    for path in references:
        node = args
        for part in path:
            node = node[part]
            partial.add(id(node))
        unknown.add(id(node))
    structural = {"type", "required", "additionalProperties", "properties", "patternProperties",
                  "propertyNames", "minProperties", "maxProperties", "items", "prefixItems",
                  "minItems", "maxItems", "dependentRequired", "dependentSchemas",
                  "allOf", "anyOf", "$ref", "$dynamicRef"}
    deferred = 0

    def check(keyword, original):
        def validate(validator, constraint, instance, parent):
            nonlocal deferred
            if id(instance) not in partial:
                yield from original(validator, constraint, instance, parent)
            elif id(instance) in unknown:
                deferred += 1
            elif keyword in structural:
                yield from original(validator, constraint, instance, parent)
            elif keyword == "if":
                before = deferred
                matches = validator.evolve(schema=constraint).is_valid(instance)
                if not matches or deferred == before:
                    branch = "then" if matches else "else"
                    if branch in parent:
                        yield from validator.descend(instance, parent[branch], schema_path=branch)
            else:
                deferred += 1
                if keyword == "oneOf":
                    # At least one branch must be possible; uniqueness needs
                    # the actual values at dispatch.
                    yield from Draft202012Validator.VALIDATORS["anyOf"](validator, constraint, instance, parent)
        return validate

    rules = {key: check(key, rule) for key, rule in Draft202012Validator.VALIDATORS.items()}
    # A nested $schema otherwise switches jsonschema's traversal back to
    # the ordinary validator. Every operation here uses the v1 2020-12 dialect.
    static_schema = deepcopy(schema)
    pending = [static_schema]
    while pending:
        subschema = pending.pop()
        if isinstance(subschema, dict):
            subschema.pop("$schema", None)
            pending.extend(DRAFT202012.subresources_of(subschema))
    return extend(Draft202012Validator, rules)(static_schema).iter_errors(args)


def build(case_yaml, registry):
    plan, marks = read_yaml(case_yaml)

    def fail(path, message):
        location = marks.get(path, marks[()])
        raise DocumentError(f"{location} {pointer(path)}: {message}")

    error = next(validators()["case"].iter_errors(plan), None)
    if error:
        fail(tuple(error.absolute_path), error.message)
    tasks = plan["tasks"]
    columns = set(round_sites(plan["flow"]).values())
    pending_refs = []
    task_has_item = {}

    def check_refs(value, path, *, final=False, has_item=False):
        for subpath, ref in _references(value):
            pending_refs.append(((*path, *subpath), ref, final, has_item))
        for location, source in _jq_filters(value, path):
            try:
                compile_filter(source)
            except ValueError as exc:
                fail(location, str(exc))

    def walk(flow, path, has_item=False):
        if isinstance(flow, str):
            if flow not in tasks:
                fail(path, f"unknown task {flow!r}")
            # A task using /item must have a binding at every invocation site.
            task_has_item[flow] = task_has_item.get(flow, True) and has_item
        elif isinstance(flow, list):
            for i, child in enumerate(flow):
                walk(child, (*path, i), has_item)
        elif "parallel" in flow:
            branches = flow["parallel"]
            deps = {key: branch.get("needs", []) for key, branch in branches.items()}
            for key, needs in deps.items():
                for i, pred in enumerate(needs):
                    if pred not in branches:
                        fail((*path, "parallel", key, "needs", i), f"unknown branch {pred!r}")
            try:
                tuple(TopologicalSorter(deps).static_order())
            except CycleError as exc:
                fail((*path, "parallel"), f"dependency cycle {exc.args[1]}")
            for key, branch in branches.items():
                walk(branch["run"], (*path, "parallel", key, "run"), has_item)
        elif "repeat" in flow:
            body = flow["repeat"]
            if "until" in body:
                check_refs(body["until"], (*path, "repeat", "until"), has_item=has_item)
            walk(body["do"], (*path, "repeat", "do"), has_item)
        elif "for_each" in flow:
            body = flow["for_each"]
            check_refs(body["in"], (*path, "for_each", "in"), has_item=has_item)
            walk(body["do"], (*path, "for_each", "do"), True)
        else:
            check_refs(flow["if"], (*path, "if"), has_item=has_item)
            walk(flow["then"], (*path, "then"), has_item)
            if "else" in flow:
                walk(flow["else"], (*path, "else"), has_item)

    walk(plan["flow"], ("flow",))
    bindings = {}
    for task_id, task in tasks.items():
        path = ("tasks", task_id)
        operation_id = task["operation_id"]
        if operation_id not in bindings:
            try:
                bindings[operation_id] = registry.resolve(operation_id)
            except ValueError as exc:
                fail((*path, "operation_id"), str(exc))
        args = task.setdefault("arguments", {})
        task.setdefault("on_error", "stop")
        task.setdefault("retries", 0)
        refs = set()
        for name, value in args.items():
            for subpath, ref in _references(value, (name,)):
                refs.add(subpath)
                pending_refs.append(((*path, "arguments", *subpath), ref, False, task_has_item.get(task_id, False)))
        schema = bindings[operation_id].input_schema
        try:
            for error in _argument_errors(schema, args, refs):
                fail((*path, "arguments", *error.absolute_path), error.message)
        except Unresolvable as exc:
            fail((*path, "operation_id"), f"cannot resolve input schema for {operation_id}: {exc}")
    for name, expr in plan["criteria"].items():
        check_refs(expr, ("criteria", name), final=True)
    for path, ref, final, has_item in pending_refs:
        segments = [seg.replace("~1", "/").replace("~0", "~") for seg in ref.split("/")[1:]]
        root = segments[0]
        if root == "item" and has_item:
            continue
        allowed = {"runs", "rounds"} if final else {"runs", "rounds", "current"}
        if root not in allowed:
            fail(path, f"view {root!r} is not available here")
        if len(segments) >= 2 and segments[1] not in (columns if root == "rounds" else tasks):
            fail(path, f"unknown {root} entry {segments[1]!r}")
    return plan, bindings
