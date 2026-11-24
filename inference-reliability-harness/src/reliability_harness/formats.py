"""YAML 1.2 core scalars, source locations and the shipped v1 JSON schemas."""
import json
import math
import re
from functools import lru_cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource


class DocumentError(ValueError):
    pass


class CoreLoader(yaml.BaseLoader):
    pass


PREFIX = "tag:yaml.org,2002:"
for suffix, pattern in [
    ("null", r"(?:~|null|Null|NULL|)"),
    ("bool", r"(?:true|True|TRUE|false|False|FALSE)"),
    ("int", r"(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)"),
    ("float", r"(?:[-+]?(?:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))"),
]:
    CoreLoader.add_implicit_resolver(PREFIX + suffix, re.compile("^" + pattern + "$"), None)


def pointer(path):
    return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in path)


def diagnostic(error):
    """Retain both the original failure and any subsequent cleanup failure."""
    messages = []
    while error is not None:
        if isinstance(error, ValidationError):
            messages.append(f"{pointer(error.absolute_path)}: {error.message}")
        else:
            messages.append(str(error) or type(error).__name__)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "\ncaused by: ".join(messages)


def read_yaml(path, *, content=None):
    path = Path(path)
    marks = {}
    active = set()

    def decode(node, at):
        pos = f"{path}:{node.start_mark.line + 1}:{node.start_mark.column + 1}"
        marks[at] = pos
        if node in active:
            raise DocumentError(f"{pos}: circular YAML alias")
        active.add(node)
        try:
            tag = node.tag.removeprefix(PREFIX)
            if isinstance(node, yaml.MappingNode) and tag == "map":
                result = {}
                for key, child in node.value:
                    if key.tag != PREFIX + "str" or not isinstance(key, yaml.ScalarNode):
                        raise DocumentError(f"{pos}: mapping keys must be strings")
                    if key.value in result:
                        raise DocumentError(f"{path}:{key.start_mark.line + 1}: duplicate key {key.value!r}")
                    result[key.value] = decode(child, (*at, key.value))
                return result
            if isinstance(node, yaml.SequenceNode) and tag == "seq":
                return [decode(child, (*at, i)) for i, child in enumerate(node.value)]
            if isinstance(node, yaml.ScalarNode):
                raw = node.value
                if tag == "str":
                    return raw
                if tag == "null" and raw.lower() in {"", "null", "~"}:
                    return None
                if tag == "bool" and raw.lower() in {"true", "false"}:
                    return raw.lower() == "true"
                if tag == "int":
                    return int(raw, 0 if raw.startswith(("0x", "0o")) else 10)
                if tag == "float":
                    # Python's infinity spelling lacks the YAML leading dot.
                    text = raw.lower().replace(".inf", "inf").replace(".nan", "nan")
                    number = float(text)
                    if not math.isfinite(number):
                        raise DocumentError(f"{pos}: expected a finite number")
                    return number
            raise DocumentError(f"{pos}: unsupported YAML value {node.tag}")
        finally:
            active.remove(node)

    try:
        raw = path.read_bytes() if content is None else content
        node = yaml.compose(raw.decode("utf-8-sig"), Loader=CoreLoader)
        if node is None:
            raise DocumentError(f"{path}: empty YAML document")
        return decode(node, ()), marks
    except (yaml.YAMLError, UnicodeError, OSError, ValueError) as exc:
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError(f"{path}: {exc}") from exc


@lru_cache(maxsize=1)
def validators():
    root = Path(__file__).resolve().parent
    if not (root / "case.schema.json").is_file():
        root = root.parents[1] / "doc"
    schemas = {}
    registry = Registry()
    for name in ("case", "result"):
        path = root / f"{name}.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["$id"] = path.as_uri()
        registry = registry.with_resource(path.as_uri(), Resource.from_contents(schema))
        schemas[name] = schema
    return {key: Draft202012Validator(value, registry=registry) for key, value in schemas.items()}
