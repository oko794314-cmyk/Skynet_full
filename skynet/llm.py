"""Gemini through Google's own SDK: streaming, function calling, a set thinking level.

Gemini 3 thinks at "high" by default, which is what made a plain "привіт" slow
in the old Skynet. Here every call names its thinking level.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from .tools.base import ToolError

RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass
class Turn:
    """One model answer: its text, its tool calls, and the raw content for history."""
    text: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)
    content: Any = None
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)


class ModelError(Exception):
    pass


_clients: dict[str, Any] = {}


def client(key: str):
    if not key:
        raise ModelError("немає ключа Gemini: додай його в Налаштуваннях (aistudio.google.com → Get API key)")
    if key not in _clients:
        from google import genai

        _clients[key] = genai.Client(api_key=key)
    return _clients[key]


def user_content(text: str):
    from google.genai import types

    return types.Content(role="user", parts=[types.Part(text=text)])


def tool_results_content(results: list[tuple[dict[str, Any], Any]]):
    from google.genai import types

    parts = []
    for call, out in results:
        resp = out if isinstance(out, dict) else {"result": out}
        parts.append(types.Part(function_response=types.FunctionResponse(id=call.get("id"), name=call["name"], response=resp)))
    return types.Content(role="user", parts=parts)


def skip_signatures(history: list[Any]) -> None:
    """Gemini checks thought signatures; for calls made by another model, use the documented skip value."""
    for c in history:
        if getattr(c, "role", "") != "model":
            continue
        for p in c.parts or []:
            if getattr(p, "function_call", None):
                p.thought_signature = b"skip_thought_signature_validator"


def _config(system: str, tools: list[dict[str, Any]], thinking: str | None):
    from google.genai import types

    cfg: dict[str, Any] = {
        "system_instruction": system,
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
    }
    if tools:
        cfg["tools"] = [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t["name"], description=t["description"],
                                      parameters_json_schema=t["parameters"]) for t in tools])]
    if thinking:
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking)
    return types.GenerateContentConfig(**cfg)


def _status(e: Exception) -> int:
    return int(getattr(e, "code", 0) or getattr(e, "status_code", 0) or 0)


class Gemini:
    def __init__(self, key: str, timeout: float = 40):
        self.key = key
        self.timeout = timeout

    async def stream(self, model: str, thinking: str | None, system: str, history: list[Any],
                     tools: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
        """Yields {"type": "text", "text"} while streaming, then {"type": "done", "turn": Turn}."""
        c = client(self.key)
        levels = [thinking, "low", None] if thinking else [None]
        level_i, retries, fixed_sigs = 0, 0, False
        last_err: Exception | None = None
        while True:
            level = levels[level_i]
            turn = Turn(model=model)
            parts: list[Any] = []
            got_any = False
            try:
                async with asyncio.timeout(self.timeout):
                    it = await c.aio.models.generate_content_stream(
                        model=model, contents=history, config=_config(system, tools, level))
                    async for chunk in it:
                        if chunk.usage_metadata:
                            turn.usage = {"in": chunk.usage_metadata.prompt_token_count or 0,
                                          "out": chunk.usage_metadata.candidates_token_count or 0,
                                          "think": chunk.usage_metadata.thoughts_token_count or 0}
                        cand = chunk.candidates[0] if chunk.candidates else None
                        if not cand or not cand.content or not cand.content.parts:
                            continue
                        for part in cand.content.parts:
                            parts.append(part)
                            if part.function_call:
                                fc = part.function_call
                                turn.calls.append({"id": fc.id, "name": fc.name, "args": dict(fc.args or {})})
                            elif part.text and not part.thought:
                                got_any = True
                                turn.text += part.text
                                yield {"type": "text", "text": part.text}
                from google.genai import types

                turn.content = types.Content(role="model", parts=parts)
                yield {"type": "done", "turn": turn}
                return
            except TimeoutError:
                raise ModelError(f"модель {model} не відповіла за {int(self.timeout)} с") from None
            except Exception as e:  # noqa: BLE001
                last_err = e
                if got_any:
                    raise ModelError(f"обрив відповіді: {str(e)[:200]}") from None
                code = _status(e)
                msg = str(e).lower()
                if code == 400 and "signature" in msg and not fixed_sigs:
                    fixed_sigs = True  # history came from another model: mark its calls as trusted
                    skip_signatures(history)
                    continue
                if code == 400 and "thinking" in msg and level_i < len(levels) - 1:
                    level_i += 1  # this model has no such thinking level: try the next one
                    continue
                if code in RETRY_STATUS and retries < 2:
                    retries += 1
                    yield {"type": "retry", "reason": f"{code}: модель перевантажена, пробую ще раз"}
                    await asyncio.sleep(retries)
                    continue
                if code in (401, 403):
                    raise ModelError("ключ Gemini не підходить (401/403)") from None
                if code == 404:
                    raise ModelError(f"немає моделі {model}: обери іншу в Налаштуваннях") from None
                if code in RETRY_STATUS:
                    raise ModelError(f"overloaded {code}: модель {model} перевантажена") from None
                raise ModelError(f"{code or ''} {str(e)[:300]}".strip()) from None


async def grounded_search(cfg: dict[str, Any], query: str) -> str:
    """Google search through Gemini (works with the free key)."""
    from google.genai import types

    c = client(cfg.get("gemini_key", ""))

    def conf(level):
        extra = {"thinking_config": types.ThinkingConfig(thinking_level=level)} if level else {}
        return types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            system_instruction="Знайди в Google і відповідай коротко українською, з конкретними фактами, датами, цінами.",
            **extra)

    r = None
    for level in (cfg.get("chat_thinking") or None, None):
        try:
            r = await asyncio.wait_for(c.aio.models.generate_content(model=cfg["chat_model"], contents=query, config=conf(level)), 30)
            break
        except asyncio.TimeoutError:
            raise ToolError("пошук не відповів за 30 с") from None
        except Exception as e:  # noqa: BLE001
            if level and _status(e) == 400 and "thinking" in str(e).lower():
                continue
            raise ToolError(f"пошук не вдався: {str(e)[:200]}") from None
    text = r.text or ""
    try:
        chunks = r.candidates[0].grounding_metadata.grounding_chunks or []
        srcs = [f"[{i + 1}] {ch.web.title}" for i, ch in enumerate(chunks[:6]) if ch.web]
        if srcs:
            text += "\n\nДжерела: " + "; ".join(srcs)
    except Exception:
        pass
    return text or "нічого не знайшов"


async def list_models(key: str) -> list[str]:
    c = client(key)
    out = []
    pager = await c.aio.models.list()
    async for m in pager:
        name = (m.name or "").removeprefix("models/")
        if "gemini" in name and "generateContent" in (m.supported_actions or []):
            out.append(name)
    return sorted(out)
