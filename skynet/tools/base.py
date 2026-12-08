"""Tool registry.

A tool is a plain function with a short description, a JSON schema for its
arguments, a permission level and a time limit. The executor checks arguments
and permissions itself, never trusting the model.
"""
from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

FREE = "free"        # read, search, open: never asks
SESSION = "session"  # changes the PC: asks once, "allow for this session" covers the rest
ALWAYS = "always"    # money, sending, deleting: asks every time


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, Any]
    required: list[str]
    func: Callable[..., Any]
    level: str = FREE
    heavy: bool = False   # a multi-step kind of task: switch to the task model
    timeout: float = 20.0

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": self.required},
        }


@dataclass
class Context:
    """What a tool can use while running."""
    cfg: dict[str, Any]
    emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    extra: dict[str, Any] = field(default_factory=dict)


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, params: dict[str, Any] | None = None, required: list[str] | None = None,
         level: str = FREE, heavy: bool = False, timeout: float = 20.0):
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        REGISTRY[name] = Tool(name, description, params or {}, required or [], fn, level, heavy, timeout)
        return fn
    return deco


class ToolError(Exception):
    """A tool failed in a way the model should hear about in plain words."""


def check_args(t: Tool, args: dict[str, Any]) -> dict[str, Any]:
    missing = [r for r in t.required if args.get(r) in (None, "")]
    if missing:
        raise ToolError(f"не вистачає аргументів: {', '.join(missing)}")
    clean: dict[str, Any] = {}
    for k, v in args.items():
        spec = t.params.get(k)
        if spec is None:
            continue  # drop unknown args instead of crashing
        typ = spec.get("type")
        try:
            if typ == "integer":
                v = int(v)
            elif typ == "number":
                v = float(v)
            elif typ == "boolean" and isinstance(v, str):
                v = v.lower() in ("1", "true", "yes", "так")
            elif typ == "string" and not isinstance(v, str):
                v = str(v)
        except (TypeError, ValueError):
            raise ToolError(f"аргумент {k} має бути {typ}") from None
        if "enum" in spec and v not in spec["enum"]:
            raise ToolError(f"{k} має бути одним із: {', '.join(map(str, spec['enum']))}")
        clean[k] = v
    return clean


async def run(t: Tool, args: dict[str, Any], ctx: Context) -> Any:
    """Run a tool with its time limit. Sync tools run in a worker thread."""
    clean = check_args(t, args)
    takes_ctx = "ctx" in inspect.signature(t.func).parameters
    if takes_ctx:
        clean["ctx"] = ctx
    if inspect.iscoroutinefunction(t.func):
        coro = t.func(**clean)
    else:
        coro = asyncio.to_thread(t.func, **clean)
    try:
        return await asyncio.wait_for(coro, t.timeout)
    except asyncio.TimeoutError:
        raise ToolError(f"не встиг за {int(t.timeout)} с") from None
