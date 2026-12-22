"""A small JSON Schema subset used twice: to validate API request bodies and
to publish the very same schemas in the OpenAPI document, so the two cannot
drift apart. Supported: type, enum, minimum/maximum, minLength/maxLength,
format: date, pattern-free objects and arrays."""
import math
from datetime import date

MAX_NUMBER = 1_000_000


def string(description=None, **extra):
    return _node("string", description, **{"maxLength": 500, **extra})


def text(description=None):
    return string(description, maxLength=50_000)


def number(description=None, minimum=0, maximum=MAX_NUMBER, **extra):
    return _node("number", description, minimum=minimum, maximum=maximum, **extra)


def integer(description=None, minimum=0, maximum=MAX_NUMBER, **extra):
    return _node("integer", description, minimum=minimum, maximum=maximum, **extra)


def boolean(description=None, **extra):
    return _node("boolean", description, **extra)


def day(description=None):
    return _node("string", description, format="date", example="2026-09-14")


def one_of(values, description=None, **extra):
    return _node("string", description, enum=list(values), **extra)


def array(items, description=None, **extra):
    return _node("array", description, items=items, **{"maxItems": 500, **extra})


def obj(properties, required=(), description=None):
    node = _node("object", description, properties=properties, additionalProperties=False)
    if required:
        node["required"] = list(required)
    return node


def nullable(node):
    out = {**node, "type": [node["type"], "null"]}
    if "enum" in node:
        out["enum"] = [*node["enum"], None]
    return out


def _node(kind, description, **extra):
    node = {"type": kind, **extra}
    if description:
        node["description"] = description
    return node


def parse_day(value):
    """ISO date within a sane range (calendar math overflows at the edges)."""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if len(value) == 10 and 2000 <= parsed.year <= 2100 else None


def _is(kind, value):
    if kind == "null":
        return value is None
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value))
    return isinstance(value, {"array": list, "object": dict}[kind])


def validate(value, node, path="body"):
    """List of readable problems; empty when the value matches."""
    kinds = node["type"] if isinstance(node["type"], list) else [node["type"]]
    if not any(_is(k, value) for k in kinds):
        return [f"{path}: expected {' or '.join(kinds)}"]
    if value is None:
        return []
    if "enum" in node and value not in node["enum"]:
        allowed = ", ".join(str(v) for v in node["enum"] if v is not None)
        return [f"{path}: must be one of {allowed}"]
    errors = []
    if isinstance(value, str):
        if node.get("format") == "date" and parse_day(value) is None:
            errors.append(f"{path}: must be a date YYYY-MM-DD between 2000 and 2100")
        if len(value.strip()) < node.get("minLength", 0):
            errors.append(f"{path}: must not be empty")
        if len(value) > node.get("maxLength", len(value)):
            errors.append(f"{path}: longer than {node['maxLength']} characters")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < node.get("minimum", value):
            errors.append(f"{path}: must be at least {node['minimum']}")
        if value > node.get("maximum", value):
            errors.append(f"{path}: must be at most {node['maximum']}")
    elif isinstance(value, list):
        if len(value) > node.get("maxItems", len(value)):
            errors.append(f"{path}: more than {node['maxItems']} items")
        for i, item in enumerate(value):
            errors += validate(item, node["items"], f"{path}[{i}]")
    elif isinstance(value, dict):
        props = node["properties"]
        errors += [f"{path}.{k}: required" for k in node.get("required", []) if k not in value]
        for key, item in value.items():
            if key not in props:
                errors.append(f"{path}.{key}: unknown field (allowed: {', '.join(props)})")
            else:
                errors += validate(item, props[key], f"{path}.{key}")
    return errors
