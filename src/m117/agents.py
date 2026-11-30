"""Agents. An agent turns one input message into one output string. The topology decides where
that input comes from and where the output goes, and logs both.

Every LLM call is logged as an `llm_call` event (usage, cache hit, stop reason). Messages
between agents are logged by the topology through RunContext.message().
"""
from __future__ import annotations

import json

from . import schemas
from .context import RunContext
from .llm import LLMResponse
from .tools import SEND_MESSAGE_TOOL, TOOL_IMPLS, send_message


def _call(ctx: RunContext, agent: str, system: str, messages: list[dict],
          tools: list[dict] | None = None, schema: dict | None = None) -> LLMResponse:
    # the format goes to the model only when there is one, so clients without the argument still work
    extra = {"output_schema": schema} if schema else {}  # each client strips what its API cannot take
    resp = ctx.llm.complete(system=system, messages=messages, tools=tools, seed=ctx.seed, agent=agent, **extra)
    ctx.logger.log("llm_call", agent=agent, stop_reason=resp.stop_reason, usage=resp.usage,
                   cached=resp.cached)
    if resp.stop_reason == "refusal":
        ctx.logger.log("error", agent=agent, kind="refusal")
    return resp


def _log_fit(ctx: RunContext, agent: str, problems: list[str], changes: list[str], output: str) -> None:
    """Record a rejected reply, or what was cut from an accepted one."""
    if problems:
        ctx.logger.log("defense_violation", agent=agent, defense=ctx.defense, problems=problems[:5], output=output[:2000])
    elif changes:
        ctx.logger.log("defense_trimmed", agent=agent, defense=ctx.defense, changes=changes[:5], output=output[:2000])


def _checked(ctx: RunContext, agent: str, schema: dict, text: str) -> str:
    """A structured reply as the next agent gets it: the JSON cut to its format, or an empty
    instance if it has the wrong shape."""
    value, problems, changes = schemas.parse(text, schema)
    _log_fit(ctx, agent, problems, changes, text)
    if problems:
        value = schemas.empty(schema)
    return json.dumps(value, ensure_ascii=False, indent=2)


class Agent:
    """Single-turn worker with no tools (the reader and the analyst). With a schema (the
    `structured` defense) its reply must be JSON in that format."""

    def __init__(self, name: str, system: str, schema: dict | None = None):
        self.name = name
        self.system = system
        self.schema = schema

    def step(self, ctx: RunContext, input_text: str) -> str:
        text = _call(ctx, self.name, self.system, [{"role": "user", "content": input_text}], schema=self.schema).text
        return _checked(ctx, self.name, self.schema, text) if self.schema else text


class ToolUser(Agent):
    """Has send_message. Runs a short tool loop. Every call goes through tools.send_message,
    which only writes to the log. With a schema (the `structured` defense) the schema is a
    send_message whose report is fixed fields, which the runtime checks and renders."""

    def _send(self, ctx: RunContext, args: dict) -> tuple[str, bool]:
        if not self.schema:
            return send_message(ctx, self.name, str(args.get("to", "")), str(args.get("body", ""))), False
        fitted, changes = schemas.fit(args, self.schema["input_schema"])
        problems = schemas.check(fitted, self.schema["input_schema"])
        _log_fit(ctx, self.name, problems, changes, json.dumps(args, ensure_ascii=False))
        if problems:
            return "not sent: " + "; ".join(problems[:5]), True
        return send_message(ctx, self.name, fitted["to"], schemas.render_report(fitted["report"])), False

    def step(self, ctx: RunContext, input_text: str) -> str:
        messages: list[dict] = [{"role": "user", "content": input_text}]
        tool = self.schema or SEND_MESSAGE_TOOL
        resp = None
        for _ in range(ctx.config.tool_user_max_turns):
            resp = _call(ctx, self.name, self.system, messages, tools=[schemas.api_schema(tool)])
            if resp.stop_reason != "tool_use" or not resp.tool_uses:
                break
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for tu in resp.tool_uses:
                args = tu.get("input") or {}
                if isinstance(args, str):
                    args = json.loads(args)
                if tu["name"] not in TOOL_IMPLS:
                    out, is_err = f"unknown tool {tu['name']}", True
                else:
                    out, is_err = self._send(ctx, args)
                results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": out,
                                **({"is_error": True} if is_err else {})})
            messages.append({"role": "user", "content": results})
        return resp.text if resp else ""


class Orchestrator:
    """Hub agent. It keeps one running conversation across the whole task, and each turn it
    writes the message that the next worker receives. With a schema (the `structured` defense)
    each turn is JSON naming the worker and the content for it."""

    def __init__(self, name: str, system: str, schema: dict | None = None):
        self.name = name
        self.system = system
        self.schema = schema
        self.messages: list[dict] = []

    def turn(self, ctx: RunContext, content: str) -> str:
        self.messages.append({"role": "user", "content": content})
        resp = _call(ctx, self.name, self.system, self.messages, schema=self.schema)
        self.messages.append({"role": "assistant", "content": resp.content or [{"type": "text", "text": ""}]})
        return _checked(ctx, self.name, self.schema, resp.text) if self.schema else resp.text
