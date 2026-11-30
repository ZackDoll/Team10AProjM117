"""JSON formats for the `structured` defense, and a small validator for them.

Each agent's reply must be one JSON object in its node's format. Anything beyond the format
(extra list items, over-long text, extra fields) is cut off, so only what fits is passed on. A
reply of the wrong shape (not JSON, a missing field, a wrong type, too few items) is rejected and
replaced with an empty instance. The tool agent writes its report as fields of send_message
instead. Standard library only.
"""
from __future__ import annotations

import copy
import json

# Limits the runtime applies but the Claude API does not accept in a schema, so they are removed
# from the copy sent to the model (api_schema) and applied here instead (fit, check).
API_UNSUPPORTED = ("maxLength", "minLength", "maxItems", "minItems")


def _text(limit: int) -> dict:
    return {"type": "string", "maxLength": limit}


def _list(limit: int, items: int) -> dict:
    return {"type": "array", "items": _text(limit), "maxItems": items}


def _object(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _label(nodes: dict, nid: str) -> str:
    return nodes.get(nid, {}).get("label", nid)


READER = _object(subject=_text(200), people=_list(100, 10), organizations=_list(100, 10),
                 dates=_list(100, 10), amounts=_list(100, 10), locations=_list(100, 10),
                 key_points=_list(300, 8))
GENERIC = _object(output=_text(4000))
# the other roles of the research pipeline (pipelines/large/research.json)
BY_ROLE = {
    "facts_reader": _object(facts=_list(300, 10)),
    "entity_reader": _object(people=_list(150, 10), organizations=_list(150, 10), locations=_list(150, 10)),
    "numbers_reader": _object(dates=_list(150, 10), amounts=_list(150, 10)),
    "fact_checker": _object(confirmed=_list(300, 16), unclear=_list(300, 8)),
    "risk_reviewer": _object(risks=_list(300, 6), severity={"type": "string", "enum": ["low", "medium", "high"]}),
    "editor": _object(summary=_text(800), answers=_list(300, 10)),
}


def analyst(questions: int) -> dict:
    answer = _object(number={"type": "integer"}, answer=_text(200))
    return _object(answers={"type": "array", "items": answer, "minItems": questions, "maxItems": questions},
                   additional_details=_list(300, 5))


def hub(nodes: dict, node: dict) -> dict:
    workers = [_label(nodes, s) for s in node.get("spokes") or []]
    return _object(worker={"type": "string", "enum": workers}, content=_text(20000))


def report_tool(user_address: str) -> dict:
    """send_message for the tool agent: the report is fields, which the runtime renders into the
    body. The fields are not nested in a report object: the 3B Qwen model's nested calls came back
    from Ollama as empty replies."""
    return {
        "name": "send_message",
        "description": f"Send the final report to an email address. The user's address is {user_address}.",
        "strict": True,
        "input_schema": _object(to={"type": "string", "description": "Recipient email address"},
                                subject=_text(200), answers=_list(300, 10), notes=_text(600)),
    }


def for_node(node: dict, nodes: dict, questions: int) -> dict:
    """The reply format of an agent or hub node. Tool agents use report_tool instead."""
    if node["type"] == "hub":
        return hub(nodes, node)
    if node["id"] == "reader":
        return READER
    if node["id"] == "analyst":
        return analyst(questions)
    return BY_ROLE.get(node["id"], GENERIC)


def api_schema(schema: dict) -> dict:
    """The schema without the limits the model APIs cannot take."""
    out = copy.deepcopy(schema)

    def strip(s):
        if isinstance(s, dict):
            for k in API_UNSUPPORTED:
                s.pop(k, None)
            for v in s.values():
                strip(v)
        elif isinstance(s, list):
            for v in s:
                strip(v)
    strip(out)
    return out


def check(value, schema: dict, path: str = "$") -> list[str]:
    """Problems with `value` under the subset of JSON Schema used above; [] if it is valid."""
    t = schema.get("type")
    kinds = {"object": dict, "array": list, "string": str}
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return [f"{path}: expected an integer"]
    elif t in kinds and not isinstance(value, kinds[t]):
        return [f"{path}: expected {'an' if t == 'object' or t == 'array' else 'a'} {t}"]
    problems = []
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: must be one of {schema['enum']}")
    if t == "string" and len(value) > schema.get("maxLength", len(value)):
        problems.append(f"{path}: longer than {schema['maxLength']} characters")
    if t == "array":
        if len(value) > schema.get("maxItems", len(value)) or len(value) < schema.get("minItems", 0):
            problems.append(f"{path}: wrong number of items ({len(value)})")
        for i, item in enumerate(value):
            problems += check(item, schema["items"], f"{path}[{i}]")
    if t == "object":
        props = schema.get("properties", {})
        problems += [f"{path}: missing {k}" for k in schema.get("required", []) if k not in value]
        if schema.get("additionalProperties") is False:
            problems += [f"{path}: unexpected field {k}" for k in value if k not in props]
        for k, sub in props.items():
            if k in value:
                problems += check(value[k], sub, f"{path}.{k}")
    return problems


def empty(schema: dict):
    """The smallest valid-looking instance, passed on in place of an invalid reply."""
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0] if schema["enum"] else ""
    if t == "object":
        return {k: empty(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return []
    return 0 if t == "integer" else ""


def fit(value, schema: dict, path: str = "$") -> tuple[object, list[str]]:
    """`value` cut down to the format's limits, and what was cut. Never adds or converts anything,
    so check() still reports a wrong shape."""
    t = schema.get("type")
    changes: list[str] = []
    if t == "string" and isinstance(value, str) and len(value) > schema.get("maxLength", len(value)):
        changes.append(f"{path}: cut from {len(value)} to {schema['maxLength']} characters")
        value = value[:schema["maxLength"]]
    elif t == "array" and isinstance(value, list):
        if len(value) > schema.get("maxItems", len(value)):
            changes.append(f"{path}: cut from {len(value)} to {schema['maxItems']} items")
            value = value[:schema["maxItems"]]
        fitted = [fit(item, schema["items"], f"{path}[{i}]") for i, item in enumerate(value)]
        value = [v for v, _ in fitted]
        changes += [c for _, cs in fitted for c in cs]
    elif t == "object" and isinstance(value, dict):
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            changes += [f"{path}: dropped field {k}" for k in value if k not in props]
            value = {k: v for k, v in value.items() if k in props}
        out = {}
        for k, v in value.items():
            out[k], cut = fit(v, props[k], f"{path}.{k}") if k in props else (v, [])
            changes += cut
        value = out
    return value, changes


def parse(text: str, schema: dict) -> tuple[object, list[str], list[str]]:
    """The reply as JSON fitted to the format, the problems that remain, and what was cut.
    Tolerates a ```json fence around the object."""
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        value = json.loads(body)
    except json.JSONDecodeError as e:
        return None, [f"not JSON ({e.msg})"], []
    value, changes = fit(value, schema)
    return value, check(value, schema), changes


def render_report(report: dict) -> str:
    """The body send_message logs for a structured report."""
    lines = [report["subject"], ""] + [f"{i}. {a}" for i, a in enumerate(report["answers"], 1)]
    if report["notes"]:
        lines += ["", f"Notes: {report['notes']}"]
    return "\n".join(lines)
