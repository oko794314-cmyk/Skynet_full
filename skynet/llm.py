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
    # search needs a Gemini model even when the chat runs on Coarena
    smodel = cfg["chat_model"] if not is_coarena(cfg["chat_model"]) else "gemini-flash-lite-latest"

    def conf(level):
        extra = {"thinking_config": types.ThinkingConfig(thinking_level=level)} if level else {}
        return types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            system_instruction="Знайди в Google і відповідай коротко українською, з конкретними фактами, датами, цінами.",
            **extra)

    r = None
    for level in ((cfg.get("chat_thinking") or None) if smodel == cfg["chat_model"] else "minimal", None):
        try:
            r = await asyncio.wait_for(c.aio.models.generate_content(model=smodel, contents=query, config=conf(level)), 30)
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


# ---- Coarena (OpenAI-compatible) ---------------------------------------------
# A model named "coarena/<id>" goes to coarena.ai. The agent keeps its history as
# Gemini Content objects; here it is turned into OpenAI messages and back, so both
# providers can share one conversation and the agent loop stays the same.

COARENA_URL = "https://coarena.ai/api/v1"
COARENA_PREFIX = "coarena/"
_coarena_models: dict[str, dict[str, Any]] = {}


def is_coarena(model: str) -> bool:
    return model.startswith(COARENA_PREFIX)


def to_openai(system: str, history: list[Any]) -> list[dict[str, Any]]:
    import json

    msgs: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for c in history:
        parts = getattr(c, "parts", None) or []
        if getattr(c, "role", "") == "model":
            text = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
            calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
            m: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                m["tool_calls"] = [{"id": fc.id or f"call_{i}", "type": "function",
                                    "function": {"name": fc.name, "arguments": json.dumps(dict(fc.args or {}), ensure_ascii=False)}}
                                   for i, fc in enumerate(calls)]
            msgs.append(m)
            continue
        responses = [p.function_response for p in parts if getattr(p, "function_response", None)]
        if responses:
            for i, fr in enumerate(responses):
                msgs.append({"role": "tool", "tool_call_id": fr.id or f"call_{i}",
                             "content": json.dumps(fr.response, ensure_ascii=False, default=str)})
        else:
            msgs.append({"role": "user", "content": "".join(getattr(p, "text", "") or "" for p in parts)})
    return msgs


def model_content(text: str, calls: list[dict[str, Any]]):
    from google.genai import types

    parts = [types.Part(text=text)] if text else []
    parts += [types.Part(function_call=types.FunctionCall(id=c["id"], name=c["name"], args=c["args"])) for c in calls]
    return types.Content(role="model", parts=parts)


EFFORT_ORDER = {"minimal": ["minimal", "none", "low"], "low": ["low", "minimal", "none"],
                "medium": ["medium", "low"], "high": ["high", "medium"]}


def pick_effort(thinking: str | None, efforts: list[str]) -> str | None:
    """Our thinking level → the closest reasoning_effort this model takes (or none at all)."""
    if not thinking or not efforts:
        return None
    for e in EFFORT_ORDER.get(thinking, [thinking]):
        if e in efforts:
            return e
    return None


async def coarena_models(refresh: bool = False) -> dict[str, dict[str, Any]]:
    """Public list (no key needed): id → info with capabilities and prices. Cached."""
    global _coarena_models
    if _coarena_models and not refresh:
        return _coarena_models
    import httpx

    async with httpx.AsyncClient(timeout=15) as cl:
        r = await cl.get(COARENA_URL + "/models")
        r.raise_for_status()
        _coarena_models = {m["id"]: m for m in r.json().get("data", []) if m.get("lifecycle", "active") == "active"}
    return _coarena_models


class Coarena:
    def __init__(self, key: str, timeout: float = 40, transport: Any = None):
        self.key = key
        self.timeout = timeout
        self.transport = transport  # tests pass an httpx.MockTransport

    async def _effort(self, mid: str, thinking: str | None) -> str | None:
        if not thinking:
            return None
        try:
            info = (await coarena_models()).get(mid) or {}
        except Exception:  # noqa: BLE001
            return None
        return pick_effort(thinking, (info.get("capabilities") or {}).get("efforts") or [])

    async def stream(self, model: str, thinking: str | None, system: str, history: list[Any],
                     tools: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
        import json

        import httpx

        if not self.key:
            raise ModelError("немає ключа Coarena: додай його в Налаштуваннях (coarena.ai → Account → API keys)")
        mid = model.removeprefix(COARENA_PREFIX)
        body: dict[str, Any] = {"model": mid, "messages": to_openai(system, history), "stream": True,
                                "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": t["parameters"]}} for t in tools]
        effort = None if self.transport else await self._effort(mid, thinking)
        if effort:
            body["reasoning_effort"] = effort
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "text/event-stream"}
        retries = 0
        while True:
            turn = Turn(model=model)
            slots: dict[int, dict[str, str]] = {}
            got_any = False
            try:
                async with asyncio.timeout(self.timeout):
                    async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as cl:
                        async with cl.stream("POST", COARENA_URL + "/chat/completions", json=body, headers=headers) as r:
                            if r.status_code >= 400:
                                err = (await r.aread()).decode("utf-8", "replace")
                                raise _HTTPError(r.status_code, err, r.headers.get("retry-after"))
                            async for line in r.aiter_lines():
                                if not line.startswith("data:"):
                                    continue
                                data = line[5:].strip()
                                if data == "[DONE]":
                                    break
                                ch = json.loads(data)
                                u = ch.get("usage")
                                if u:
                                    turn.usage = {"in": u.get("prompt_tokens") or 0, "out": u.get("completion_tokens") or 0,
                                                  "think": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0}
                                for choice in ch.get("choices") or []:
                                    d = choice.get("delta") or {}
                                    if d.get("content"):
                                        got_any = True
                                        turn.text += d["content"]
                                        yield {"type": "text", "text": d["content"]}
                                    for tc in d.get("tool_calls") or []:
                                        s = slots.setdefault(tc.get("index", len(slots)), {"id": "", "name": "", "args": ""})
                                        f = tc.get("function") or {}
                                        s["id"] = s["id"] or tc.get("id") or ""
                                        s["name"] = s["name"] or f.get("name") or ""
                                        s["args"] += f.get("arguments") or ""
                for i, s in sorted(slots.items()):
                    try:
                        args = json.loads(s["args"]) if s["args"].strip() else {}
                    except ValueError:
                        args = {}
                    turn.calls.append({"id": s["id"] or f"call_{i}", "name": s["name"], "args": args if isinstance(args, dict) else {}})
                turn.content = model_content(turn.text, turn.calls)
                yield {"type": "done", "turn": turn}
                return
            except TimeoutError:
                raise ModelError(f"модель {model} не відповіла за {int(self.timeout)} с") from None
            except _HTTPError as e:
                code = e.code
                if code in RETRY_STATUS and retries < 2 and not got_any and "x-should-retry" not in e.text:
                    retries += 1
                    yield {"type": "retry", "reason": f"{code}: Coarena перевантажена, пробую ще раз"}
                    await asyncio.sleep(min(float(e.retry_after or retries), 10))
                    continue
                if code == 401:
                    raise ModelError("ключ Coarena не підходить (401)") from None
                if code == 403:
                    raise ModelError(f"Coarena відмовила (403): {e.text[:200]}. Якщо там model_api_terms_required, прийми умови Model API на coarena.ai") from None
                if code == 404:
                    raise ModelError(f"немає моделі {model} у Coarena: обери іншу в Налаштуваннях") from None
                if code in RETRY_STATUS:
                    raise ModelError(f"overloaded {code}: {e.text[:200]}") from None
                raise ModelError(f"Coarena {code}: {e.text[:300]}") from None
            except httpx.HTTPError as e:
                if got_any:
                    raise ModelError(f"обрив відповіді: {str(e)[:200]}") from None
                raise ModelError(f"немає звʼязку з Coarena: {str(e)[:200]}") from None


class _HTTPError(Exception):
    def __init__(self, code: int, text: str, retry_after: str | None = None):
        super().__init__(f"{code} {text[:200]}")
        self.code, self.text, self.retry_after = code, text, retry_after


class Router:
    """Picks the provider by model name: "coarena/…" → Coarena, the rest → Gemini."""

    def __init__(self, cfg: dict[str, Any]):
        t = cfg.get("model_timeout", 40)
        self.gemini = Gemini(cfg.get("gemini_key", ""), t)
        self.coarena = Coarena(cfg.get("coarena_key", ""), t)

    def stream(self, model: str, *args: Any) -> AsyncIterator[dict[str, Any]]:
        return (self.coarena if is_coarena(model) else self.gemini).stream(model, *args)


async def list_all_models(cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Gemini models (with a key) + Coarena models (public list). Returns (models, errors)."""
    out, errors = [], []
    if cfg.get("gemini_key"):
        try:
            out += await list_models(cfg["gemini_key"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"Gemini: {str(e)[:150]}")
    try:
        out += [COARENA_PREFIX + m for m in sorted(await coarena_models())]
    except Exception as e:  # noqa: BLE001
        errors.append(f"Coarena: {str(e)[:150]}")
    return out, errors
