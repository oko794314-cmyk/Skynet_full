"""Models: Gemini through Google's own SDK, and any OpenAI-compatible provider (Coarena).

Gemini 3 thinks at "high" by default, which is what made a plain "привіт" slow
in the old Skynet. Here every Gemini call names its thinking level.

A model name picks the provider: "gemini-flash-latest" goes to Google,
"coarena/claude-haiku-5-5" goes to Coarena. History is kept in one neutral
format, so a conversation can move between providers:
  {"role": "user", "text"}
  {"role": "assistant", "text", "calls": [{"id", "name", "args"}], "raw", "provider"}
  {"role": "tool", "results": [{"id", "name", "output"}]}
"""
from __future__ import annotations

import asyncio
import os
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from .tools.base import ToolError

RETRY_STATUS = {429, 500, 502, 503, 504}
PROVIDERS = {"coarena": ("coarena_key", "coarena_base"), "local": ("local_key", "local_base")}
# Thinking levels that switch on the local model's reasoning; anything else (minimal, low, none) keeps it off.
LOCAL_THINKING = {"medium", "high"}
# The local server holds this many tokens (qwen-start: -c 16384); history is folded into a summary at COMPACT_SHARE.
LOCAL_CTX = 16384
COMPACT_SHARE = 0.68
IMAGE_TOKENS = 1200  # rough cost of one screenshot
CONTEXT_OVERFLOW = "context overflow"
OVERFLOW_HINTS = re.compile(r"context|exceed|n_ctx|too long|too many tokens", re.I)


@dataclass
class Turn:
    """One model answer: its text, its tool calls, and the provider's raw content."""
    text: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)
    raw: Any = None
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)


class ModelError(Exception):
    pass


def split_model(name: str) -> tuple[str, str]:
    """'coarena/claude-haiku-5-5' -> ('coarena', 'claude-haiku-5-5'); plain names are Gemini."""
    if "/" in name:
        prov, model = name.split("/", 1)
        if prov in PROVIDERS:
            return prov, model
    return "gemini", name


def make_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:12]


# ---- Gemini -------------------------------------------------------------------

_clients: dict[str, Any] = {}


def client(key: str):
    if not key:
        raise ModelError("немає ключа Gemini: додай його в Налаштуваннях (aistudio.google.com → Get API key)")
    if key not in _clients:
        from google import genai

        _clients[key] = genai.Client(api_key=key)
    return _clients[key]


def to_gemini(history: list[dict[str, Any]]) -> list[Any]:
    from google.genai import types

    out = []
    for m in history:
        if m["role"] == "user":
            out.append(types.Content(role="user", parts=[types.Part(text=m["text"])]))
        elif m["role"] == "assistant":
            if m.get("provider") == "gemini" and m.get("raw") is not None:
                out.append(m["raw"])  # keeps Gemini's thought signatures
                continue
            parts = []
            if m.get("text"):
                parts.append(types.Part(text=m["text"]))
            for c in m.get("calls", []):
                # calls made by another model: Gemini's documented "skip" signature
                parts.append(types.Part(function_call=types.FunctionCall(id=c["id"], name=c["name"], args=c["args"]),
                                        thought_signature=b"skip_thought_signature_validator"))
            out.append(types.Content(role="model", parts=parts or [types.Part(text=" ")]))
        elif m["role"] == "tool":
            parts = [types.Part(function_response=types.FunctionResponse(
                id=r["id"], name=r["name"], response=r["output"] if isinstance(r["output"], dict) else {"result": r["output"]}))
                for r in m["results"]]
            for r in m["results"]:
                if r.get("image"):  # the screenshot travels next to the tool's answer
                    parts.append(types.Part.from_bytes(data=r["image"], mime_type="image/jpeg"))
            out.append(types.Content(role="user", parts=parts))
    return out


def skip_signatures(contents: list[Any]) -> None:
    for c in contents:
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
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking, include_thoughts=False)
    return types.GenerateContentConfig(**cfg)


def clean_start(text: str, so_far: str, signed: bool = False) -> str:
    """Flash-Lite sometimes leaks scraps of its reasoning before the answer
    («thought…», «romb», «ised», «Badge{"number": 1}»). Only the very start of an answer is cleaned."""
    if so_far.strip():
        return text
    t = text.lstrip()
    low = t.lower()
    i = low.find("thought", 0, 25)
    if i != -1:
        rest = t[i + 7:]
        while rest.lower().startswith(("thought", " thought")):
            rest = rest.lstrip()[7:]
        return rest.lstrip()
    if signed and t and len(t) <= 30 and ("{" in t or (" " not in t and all(ord(ch) < 128 for ch in t))):
        return ""
    return text


def _status(e: Exception) -> int:
    return int(getattr(e, "code", 0) or getattr(e, "status_code", 0) or 0)


class Gemini:
    def __init__(self, key: str, timeout: float = 40):
        self.key = key
        self.timeout = timeout

    async def stream(self, model: str, thinking: str | None, system: str, history: list[dict[str, Any]],
                     tools: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
        """Yields {"type": "text", "text"} while streaming, then {"type": "done", "turn": Turn}."""
        c = client(self.key)
        contents = to_gemini(history)
        levels = [thinking, "low", None] if thinking else [None]
        level_i, retries, fixed_sigs = 0, 0, False
        while True:
            level = levels[level_i]
            turn = Turn(model=model)
            parts: list[Any] = []
            got_any = False
            try:
                async with asyncio.timeout(self.timeout):
                    it = await c.aio.models.generate_content_stream(
                        model=model, contents=contents, config=_config(system, tools, level))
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
                                if not fc.id:
                                    fc.id = make_call_id()
                                turn.calls.append({"id": fc.id, "name": fc.name, "args": dict(fc.args or {})})
                            elif part.text and not part.thought:
                                txt = clean_start(part.text, turn.text, bool(getattr(part, "thought_signature", None)))
                                if not txt:
                                    continue
                                got_any = True
                                turn.text += txt
                                yield {"type": "text", "text": txt}
                from google.genai import types

                turn.raw = types.Content(role="model", parts=parts)
                yield {"type": "done", "turn": turn}
                return
            except TimeoutError:
                raise ModelError(f"модель {model} не відповіла за {int(self.timeout)} с") from None
            except Exception as e:  # noqa: BLE001
                if got_any:
                    raise ModelError(f"обрив відповіді: {str(e)[:200]}") from None
                code = _status(e)
                msg = str(e).lower()
                if code == 400 and "signature" in msg and not fixed_sigs:
                    fixed_sigs = True  # history came from another model: mark its calls as trusted
                    skip_signatures(contents)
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


# ---- OpenAI-compatible (Coarena) ----------------------------------------------

def to_openai(system: str, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in history:
        if m["role"] == "user":
            msgs.append({"role": "user", "content": m["text"]})
        elif m["role"] == "assistant":
            a: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
            if m.get("calls"):
                a["tool_calls"] = [{"id": c["id"], "type": "function",
                                    "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}}
                                   for c in m["calls"]]
            if a["content"] is None and "tool_calls" not in a:
                a["content"] = ""
            msgs.append(a)
        elif m["role"] == "tool":
            images = []
            for r in m["results"]:
                out = r["output"]
                msgs.append({"role": "tool", "tool_call_id": r["id"],
                             "content": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)})
                if r.get("image"):
                    images.append(r["image"])
            if images:  # tool messages are text-only in this API: the picture goes in a user message
                import base64

                msgs.append({"role": "user", "content": [{"type": "text", "text": "Скрін екрана:"}] + [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}}
                    for i in images]})
    return msgs


async def local_up(base: str, timeout: float = 3) -> bool:
    """Is llama-server answering? Its /health lives next to /v1."""
    root = base.rstrip("/").removesuffix("/v1")
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            r = await http.get(f"{root}/health")
        return r.status_code == 200
    except httpx.HTTPError:
        return False


async def start_local(base: str, script: str, wait: float = 180) -> bool:
    """Runs the start script (it starts llama-server hidden and returns) and waits for /health."""
    if await local_up(base):
        return True
    if not script:
        return False
    try:
        proc = await asyncio.create_subprocess_exec("cmd", "/c", script, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL,
                                                    creationflags=0x08000000 if os.name == "nt" else 0)  # no console
    except OSError:
        return False
    loop = asyncio.get_running_loop()
    end = loop.time() + wait
    while loop.time() < end:
        if await local_up(base):
            return True
        if proc.returncode not in (None, 0):
            return False
        await asyncio.sleep(2)
    return False


class OpenAICompat:
    def __init__(self, provider: str, key: str, base: str, timeout: float = 40, start: str = ""):
        self.provider, self.key, self.base, self.timeout = provider, key, base.rstrip("/"), timeout
        self.local = provider == "local"
        self.start = start

    async def stream(self, model: str, thinking: str | None, system: str, history: list[dict[str, Any]],
                     tools: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
        if not self.key and not self.local:
            raise ModelError(f"немає ключа {self.provider}: додай його в Налаштуваннях")
        body: dict[str, Any] = {"model": model, "messages": to_openai(system, history), "stream": True,
                                "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        if self.local:
            # Qwen thinks by default; for chat and tools it only costs time. Turn it on for medium/high.
            think = (thinking or "") in LOCAL_THINKING
            body["chat_template_kwargs"] = {"enable_thinking": think}
            body["max_tokens"] = 4096 if think else 2048  # a looping answer cannot eat the whole context
            if not await local_up(self.base):
                yield {"type": "retry", "reason": "запускаю локальну модель Qwen (до 1 хв)"}
                if not await start_local(self.base, self.start):
                    raise ModelError("локальна модель не запустилась: перевір C:\\AI\\qwen-start.bat і логи в C:\\AI\\logs")
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        retries = 0
        while True:
            turn = Turn(model=f"{self.provider}/{model}")
            calls: dict[int, dict[str, Any]] = {}
            got_any = False
            try:
                async with asyncio.timeout(self.timeout):
                    async with httpx.AsyncClient(timeout=self.timeout) as http:
                        async with http.stream("POST", f"{self.base}/chat/completions", json=body, headers=headers) as r:
                            if r.status_code != 200:
                                text = (await r.aread()).decode("utf-8", "replace")[:300]
                                raise httpx.HTTPStatusError(text, request=r.request, response=r)
                            async for line in r.aiter_lines():
                                if not line.startswith("data:"):
                                    continue
                                data = line[5:].strip()
                                if data == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data)
                                except ValueError:
                                    continue
                                if ev.get("usage"):
                                    u = ev["usage"]
                                    turn.usage = {"in": u.get("prompt_tokens", 0), "out": u.get("completion_tokens", 0),
                                                  "think": (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0}
                                for ch in ev.get("choices") or []:
                                    d = ch.get("delta") or {}
                                    if d.get("content"):
                                        got_any = True
                                        turn.text += d["content"]
                                        yield {"type": "text", "text": d["content"]}
                                    for tc in d.get("tool_calls") or []:
                                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                                        if tc.get("id"):
                                            slot["id"] = tc["id"]
                                        fn = tc.get("function") or {}
                                        if fn.get("name"):
                                            slot["name"] += fn["name"]
                                        if fn.get("arguments"):
                                            slot["args"] += fn["arguments"]
                for i in sorted(calls):
                    c = calls[i]
                    try:
                        args = json.loads(c["args"]) if c["args"].strip() else {}
                    except ValueError:
                        args = loose_json(c["args"])
                    turn.calls.append({"id": c["id"] or make_call_id(), "name": c["name"], "args": args})
                if not turn.calls and ("<tool_call>" in turn.text or "<function=" in turn.text):
                    # The server did not parse the model's call (a long answer, a template quirk): parse it here.
                    known = {t["name"] for t in tools}
                    clean, found = parse_text_calls(turn.text, known)
                    if found:
                        turn.text, turn.calls = clean, found
                yield {"type": "done", "turn": turn}
                return
            except TimeoutError:
                raise ModelError(f"модель {model} не відповіла за {int(self.timeout)} с") from None
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if got_any:
                    raise ModelError(f"обрив відповіді: {code}") from None
                if code in RETRY_STATUS and retries < 2:
                    retries += 1
                    yield {"type": "retry", "reason": f"{code}: {self.provider} перевантажений або ліміт, пробую ще раз"}
                    await asyncio.sleep(retries * 1.5)
                    continue
                if code == 400 and OVERFLOW_HINTS.search(str(e)):
                    raise ModelError(f"{CONTEXT_OVERFLOW}: {self.provider}/{model} {str(e)[:150]}") from None
                if code == 403 and "terms" in str(e).lower():
                    raise ModelError(f"{self.provider}: спершу прийми умови Model API на сайті ({str(e)[:120]})") from None
                if code in (401, 403):
                    raise ModelError(f"ключ {self.provider} не підходить ({code}): {str(e)[:150]}") from None
                if code == 404:
                    raise ModelError(f"немає моделі {model} у {self.provider}: {str(e)[:150]}") from None
                if code in RETRY_STATUS:
                    raise ModelError(f"overloaded {code}: {self.provider}/{model} {str(e)[:150]}") from None
                raise ModelError(f"{self.provider} {code}: {str(e)[:300]}") from None
            except httpx.HTTPError as e:
                if got_any or retries >= 1:
                    raise ModelError(f"немає зв'язку з {self.provider}: {str(e)[:150]}") from None
                retries += 1
                await asyncio.sleep(1)


# ---- Tool calls written as text (Qwen / Hermes style) ------------------------------------

_TC_JSON = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_TC_XML = re.compile(r"<function=([\w.-]+)>(.*?)</function>", re.S)
_TC_PARAM = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", re.S)


def loose_json(s: str) -> dict[str, Any]:
    """Best effort for slightly broken JSON arguments (single quotes, trailing commas, a cut-off brace)."""
    s = (s or "").strip()
    if not s:
        return {}
    for attempt in (s, s + "}", re.sub(r",\s*([}\]])", r"\1", s), s.replace("'", '"')):
        try:
            v = json.loads(attempt)
            return v if isinstance(v, dict) else {}
        except ValueError:
            continue
    return {}


def parse_text_calls(text: str, known: set[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Finds <tool_call>{"name", "arguments"}</tool_call> and <function=x><parameter=y>v</parameter></function>
    blocks in an answer. Returns (the text without them, the calls). Unknown tool names are ignored."""
    calls: list[dict[str, Any]] = []
    for m in _TC_JSON.finditer(text):
        d = loose_json(m.group(1))
        name = d.get("name") or (d.get("function") or {}).get("name")
        args = d.get("arguments", d.get("parameters", {}))
        if isinstance(args, str):
            args = loose_json(args)
        if name and (not known or name in known):
            calls.append({"id": make_call_id(), "name": name, "args": args if isinstance(args, dict) else {}})
    for m in _TC_XML.finditer(text):
        name = m.group(1)
        args: dict[str, Any] = {}
        for pm in _TC_PARAM.finditer(m.group(2)):
            raw = pm.group(2)
            try:
                args[pm.group(1)] = json.loads(raw)
            except ValueError:
                args[pm.group(1)] = raw
        if not known or name in known:
            calls.append({"id": make_call_id(), "name": name, "args": args})
    clean = _TC_XML.sub("", _TC_JSON.sub("", text))
    clean = re.sub(r"</?tool_call>", "", clean).strip()
    return clean, calls


# ---- Context compaction (local model: 16K tokens) -------------------------------

def estimate_tokens(system: str, history: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    """Rough token count of a request: ~3.5 characters a token for mixed Ukrainian/JSON, plus screenshots."""
    chars = len(system) + len(json.dumps(tools or [], ensure_ascii=False))
    images = 0
    for m in history:
        chars += len(m.get("text") or "") + 8
        for c in m.get("calls", []):
            chars += len(c["name"]) + len(json.dumps(c["args"], ensure_ascii=False)) + 20
        for r in m.get("results", []):
            out = r["output"]
            chars += len(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)) + 20
            images += 1 if r.get("image") else 0
    return int(chars / 3.5) + images * IMAGE_TOKENS


def _blocks(history: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Splits history into units that must stay together: an assistant turn with calls plus its tool results."""
    out: list[list[dict[str, Any]]] = []
    for m in history:
        if m["role"] == "tool" and out and out[-1][-1]["role"] == "assistant" and out[-1][-1].get("calls"):
            out[-1].append(m)
        else:
            out.append([m])
    return out


def plan_compaction(system: str, history: list[dict[str, Any]], tools: list[dict[str, Any]],
                    limit: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Which messages to fold into a summary so the request fits in `limit` tokens.

    Returns (old, task, recent): `old` goes into the summary; `task` is the latest user message, kept word for word
    when it is not already in `recent`; `recent` are the newest whole blocks (never a call without its result).
    None when nothing needs folding or nothing can be folded."""
    if estimate_tokens(system, history, tools) <= limit:
        return None
    blocks = _blocks(history)
    last_user = max((i for i, b in enumerate(blocks) if b[0]["role"] == "user"), default=None)
    budget = limit * 0.6 - estimate_tokens(system, [], tools)  # room for verbatim messages after the summary
    keep: list[list[dict[str, Any]]] = []
    for b in reversed(blocks):  # newest blocks first, as many as fit, at least one
        if keep and estimate_tokens("", [m for k in keep for m in k] + b) > budget:
            break
        keep.insert(0, b)
    first_kept = len(blocks) - len(keep)
    if first_kept == 0:
        return None
    task: list[dict[str, Any]] = []
    if last_user is not None and last_user < first_kept:
        task = blocks[last_user]
    old = [m for i, b in enumerate(blocks[:first_kept]) if i != last_user or not task for m in b]
    if not old:
        return None
    return old, task, [m for b in keep for m in b]


def transcript(msgs: list[dict[str, Any]], cap: int = 2000) -> str:
    lines = []
    for m in msgs:
        if m["role"] == "user":
            lines.append("Людина: " + (m.get("text") or ""))
        elif m["role"] == "assistant":
            if m.get("text"):
                lines.append("Skynet: " + m["text"])
            for c in m.get("calls", []):
                lines.append(f"Skynet викликав {c['name']}({json.dumps(c['args'], ensure_ascii=False)[:200]})")
        elif m["role"] == "tool":
            for r in m["results"]:
                out = r["output"] if isinstance(r["output"], str) else json.dumps(r["output"], ensure_ascii=False)
                lines.append(f"Результат {r['name']}: {out[:cap]}")
    return "\n".join(lines)


SUMMARY_PROMPT = ("Стисни цю частину розмови людини з Skynet (помічником на ПК) у короткий зміст українською, "
                  "до 200 слів. Збережи: що людина хоче, факти, імена, шляхи до файлів, числа, що вже зроблено "
                  "(які інструменти спрацювали чи ні) і що ще не завершено. Без вступу.")


async def compact_history(model_api: Any, model: str, system: str, history: list[dict[str, Any]],
                          tools: list[dict[str, Any]], limit: int) -> list[dict[str, Any]] | None:
    """Folds older turns into one summary message so the next request fits. Returns the new history, or None."""
    plan = plan_compaction(system, history, tools, limit)
    if plan is None:
        return None
    old, task, recent = plan
    text = transcript(old, 500)
    if len(text) > 30000:  # keep how it started and the latest part; the middle matters least
        text = text[:8000] + "\n…\n" + text[-22000:]
    summary = ""
    try:
        async for ev in model_api.stream(model, None, SUMMARY_PROMPT, [{"role": "user", "text": text}], []):
            if ev["type"] == "done":
                summary = ev["turn"].text.strip()
    except ModelError:
        summary = ""
    if not summary:  # the model could not summarise: keep the newest lines of the old part as they are
        summary = "(стислий запис) " + transcript(old, 300)[-2500:]
    head = [{"role": "user", "text": "[Короткий зміст попередньої частини розмови]\n" + summary},
            {"role": "assistant", "text": "Зрозумів, продовжую з цього місця.", "calls": [], "provider": "compact"}]
    return head + task + recent


class Router:
    """Sends each call to the provider its model name points to."""

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self._cache: dict[str, Any] = {}

    def _for(self, provider: str):
        if provider not in self._cache:
            t = self.cfg.get("model_timeout", 40)
            if provider == "gemini":
                self._cache[provider] = Gemini(self.cfg.get("gemini_key", ""), t)
            else:
                key_f, base_f = PROVIDERS[provider]
                if provider == "local":
                    self._cache[provider] = OpenAICompat(provider, self.cfg.get(key_f, ""), self.cfg.get(base_f, ""),
                                                         self.cfg.get("local_timeout", 300), self.cfg.get("local_start", ""))
                else:
                    self._cache[provider] = OpenAICompat(provider, self.cfg.get(key_f, ""), self.cfg.get(base_f, ""), t)
        return self._cache[provider]

    def stream(self, model: str, thinking: str | None, system: str, history: list[dict[str, Any]],
               tools: list[dict[str, Any]]):
        provider, name = split_model(model)
        return self._for(provider).stream(name, thinking, system, history, tools)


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


async def list_models(cfg: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if cfg.get("gemini_key"):
        try:
            pager = await client(cfg["gemini_key"]).aio.models.list()
            async for m in pager:
                name = (m.name or "").removeprefix("models/")
                if "gemini" in name and "generateContent" in (m.supported_actions or []):
                    out.append(name)
        except Exception:
            pass
    for prov, (key_f, base_f) in PROVIDERS.items():
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                r = await http.get(f"{cfg[base_f].rstrip('/')}/models",
                                   headers={"Authorization": f"Bearer {cfg[key_f]}"} if cfg.get(key_f) else {})
            out += [f"{prov}/{m['id']}" for m in r.json().get("data", []) if m.get("id")]
        except Exception:
            pass
    return sorted(out)
