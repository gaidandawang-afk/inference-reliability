"""JSON Pointer and three-valued predicates shared by online and offline runs."""
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from itertools import islice
from operator import ge, gt, le, lt
import re

import jq

class EvaluationError(ValueError):
    def __init__(self, message, code="reference_missing"):
        super().__init__(message)
        self.code = code


AMBIGUOUS = object()
_ORDER = {"lt": lt, "le": le, "gt": gt, "ge": ge}


@lru_cache(maxsize=256)
def compile_filter(source):
    # The filter receives its observations as one JSON value. Parentheses keep
    # module imports out of the expression; these builtins have external inputs.
    prefix = ('def env: error("env is unavailable"); def now: error("now is unavailable"); '
              'def input: error("input is unavailable"); def inputs: error("inputs is unavailable"); '
              'null as $ENV | ')
    return jq.compile(prefix + "(\n" + source + "\n)")


def _jq_test(source, values):
    view = dict(values)
    if "current" in view:
        view["current"] = {key: value for key, value in view["current"].items() if value is not AMBIGUOUS}
    try:
        results = list(islice(compile_filter(source).input_value(view), 2))
    except (ValueError, TypeError, OverflowError) as exc:
        raise EvaluationError(f"jq: {exc}") from exc
    if len(results) != 1 or type(results[0]) is not bool:
        raise EvaluationError("jq predicate did not produce a single boolean")
    return results[0]


def lookup(pointer, values):
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise EvaluationError(f"invalid JSON Pointer {pointer!r}")
    path = ""
    for token in pointer[1:].split("/"):
        path += "/" + token
        key = token.replace("~1", "/").replace("~0", "~")
        try:
            if isinstance(values, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", key):
                    raise EvaluationError(f"invalid array index at {path}")
                if len(key) > len(str(len(values))):
                    raise IndexError
                values = values[int(key)]
            elif isinstance(values, Mapping):
                values = values[key]
            else:
                raise EvaluationError(f"cannot traverse {path} in {pointer}")
        except (KeyError, IndexError, OverflowError):
            detail = path if path == pointer else f"{path} in {pointer}"
            raise EvaluationError(f"missing {detail}") from None
        if values is AMBIGUOUS:
            raise EvaluationError(f"ambiguous {path} in {pointer}", "reference_ambiguous")
    if isinstance(values, dict) and any(v is AMBIGUOUS for v in values.values()):
        raise EvaluationError(f"ambiguous member of {pointer}", "reference_ambiguous")
    return values


def _equal(left, right):
    if type(left) in (float, int) and type(right) in (float, int):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(v, right[k]) for k, v in left.items())
    return left == right


def _value(expr, values):
    if not isinstance(expr, dict):
        return expr
    if "ref" in expr:
        return lookup(expr["ref"], values)
    pointer = expr["count"]["ref"]
    value = lookup(pointer, values)
    if not isinstance(value, list):
        raise EvaluationError(f"count expects an array at {pointer}")
    return len(value)


def test(expression, values):
    if isinstance(expression, bool):
        return expression
    op, args = next(iter(expression.items()))
    if op == "jq":
        return _jq_test(args, values)
    if op == "ref":
        value = lookup(args, values)
        if type(value) is not bool:
            raise EvaluationError(f"expected a boolean at {args}")
        return value
    if op == "not":
        return not test(args, values)
    if op in ("and", "or"):
        decisive = op == "or"
        first_error = None
        for child in args:
            try:
                if test(child, values) is decisive:
                    return decisive
            except EvaluationError as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error
        return not decisive
    left, right = (_value(child, values) for child in args)
    if op in ("eq", "ne"):
        return _equal(left, right) == (op == "eq")
    if type(left) not in (float, int) or type(right) not in (float, int):
        raise EvaluationError(f"{op} expects two numbers in {expression!r}")
    return _ORDER[op](left, right)


def evaluate(criteria, record):
    if type(record.get("record_version")) is not int or record["record_version"] != 1:
        raise ValueError(f"unsupported record_version {record.get('record_version')!r}")
    results = record["criterion_results"] = {}
    if (record.get("error") or {}).get("stage") in ("planning", "environment"):
        return None
    values = {"rounds": record["rounds"], "runs": record["runs"]}
    for name, expression in criteria.items():
        try:
            results[name] = {"value": test(expression, values)}
        except EvaluationError as exc:
            results[name] = {"value": None, "reason": str(exc)}
    truth_values = [item["value"] for item in results.values()]
    if False in truth_values:
        return False
    return None if None in truth_values else True


def replay(result):
    """Recalculate an archived result without changing its execution facts."""
    copy = deepcopy(result)
    record = copy["record"]
    copy["verdict"] = evaluate(record.get("criteria"), record)
    return copy
