"""Protocols: the person's own chains of actions. They run without AI, instantly and for free.

Also the quick commands (volume, pause, open a program) that need no model at all.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any

from . import config
from .tools import base
from .tools.base import FREE, ToolError, tool, section

section(__name__, "memory")

_lock = threading.Lock()

DEFAULT_PROTOCOLS: list[dict[str, Any]] = [
    {"name": "Навчання", "phrases": ["режим навчання", "протокол навчання", "навчання"],
     "say": "Режим навчання: Discord закрито, гучність 30%, лофі грає.",
     "steps": [{"tool": "close_app", "args": {"name": "discord"}},
               {"tool": "set_volume", "args": {"percent": 30}},
               {"tool": "play_youtube", "args": {"query": "lofi hip hop radio beats to relax/study to"}}]},
    {"name": "Гра", "phrases": ["ігровий режим", "режим гри", "протокол гра"],
     "say": "Ігровий режим: Steam відкрито, гучність 70%.",
     "steps": [{"tool": "open_app", "args": {"name": "steam"}},
               {"tool": "set_volume", "args": {"percent": 70}}]},
]


def _path():
    return config.home() / "protocols.json"


def load() -> list[dict[str, Any]]:
    p = _path()
    if not p.exists():
        return [dict(x) for x in DEFAULT_PROTOCOLS]
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return [dict(x) for x in DEFAULT_PROTOCOLS]


def save_all(items: list[dict[str, Any]]) -> None:
    with _lock:
        _path().write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")


WAKE = re.compile(r"^(скайнет|skynet|скай)[\s,!.:-]*", re.I)


def clean(text: str) -> str:
    t = WAKE.sub("", text.strip()).lower()
    t = re.sub(r"[!?.,…]+$", "", t).strip()
    return " ".join(t.split())


def match(text: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    t = clean(text)
    for p in items if items is not None else load():
        names = [x.lower() for x in p.get("phrases", [])] + [p["name"].lower(),
                 "протокол " + p["name"].lower(), "режим " + p["name"].lower()]
        if t in names:
            return p
    return None


# ---- Quick commands without a model -----------------------------------------

SPLIT = re.compile(r"\s*(?:,|;|\bі\b|\bй\b|\bта\b|\bа також\b|\bі ще\b)\s*")
MINIMIZE_ALL = {"згорни все", "згорни всі вікна", "згорни вікна", "згорни всі вкладки", "покажи робочий стіл",
                "сховай всі вікна", "сховай все", "робочий стіл"}
CAPABILITY_PHRASES = {"що ти вмієш", "що вмієш", "що ти можеш", "що ти не вмієш", "твої можливості", "можливості",
                      "що ти вмієш робити", "список можливостей", "допомога", "help", "що вмієш і не вмієш"}
RESTORE_ALL = {"поверни вікна", "розгорни все", "розгорни всі вікна", "поверни всі вікна"}


def quick(text: str) -> list[tuple[str, dict[str, Any]]] | None:
    """A plain command that needs no thinking: a list of (tool, args), or None."""
    t = clean(text)
    if t in CAPABILITY_PHRASES:
        return [("capabilities", {})]
    m = re.fullmatch(r"(?:постав |зроби |встанови )?(?:гучність|звук)(?: на)? (\d{1,3})(?: ?%| відсотків)?", t)
    if m:
        return [("set_volume", {"percent": int(m.group(1))})]
    if t in ("пауза", "стоп музика", "продовж", "грай", "play", "pause"):
        return [("media_key", {"action": "play_pause"})]
    if t in ("наступний трек", "наступна пісня", "далі трек", "next"):
        return [("media_key", {"action": "next"})]
    if t in ("попередній трек", "попередня пісня"):
        return [("media_key", {"action": "previous"})]
    if t in ("вимкни звук", "без звуку", "mute"):
        return [("media_key", {"action": "mute"})]
    if t in ("вийди з повного екрана", "вийди з повноекранного", "згорни відео"):
        return [("exit_fullscreen", {})]
    m = re.fullmatch(r"(?:постав |зроби |встанови )?яскравість(?: екрана)?(?: на)? (\d{1,3})(?: ?%| відсотків)?", t)
    if m:
        return [("set_brightness", {"percent": int(m.group(1))})]
    if re.fullmatch(r"заблокуй (?:комп|пк|комп'ютер|компʼютер|екран|комп’ютер)", t):
        return [("lock_pc", {})]
    if t in ("зроби скрін", "зроби скріншот", "скрін", "скріншот", "сфоткай екран"):
        return [("save_screenshot", {})]
    m = re.fullmatch(r"(?:відкрий )?налаштування (.{2,30})", t)
    if m:
        from .tools.system import SETTINGS

        if m.group(1) in SETTINGS:
            return [("open_settings", {"page": m.group(1)})]
    if t in MINIMIZE_ALL:
        return [("window", {"action": "minimize_all"})]
    if t in RESTORE_ALL:
        return [("window", {"action": "restore_all"})]
    m = re.fullmatch(r"(?:відкрий|запусти|відкрити|запустити) (?:програми |програму )?(.{2,120})", t)
    if m:
        from .tools.pc import find_app

        names = [n for n in SPLIT.split(m.group(1)) if n]
        if names and len(names) <= 6 and all(find_app(n) for n in names):
            return [("open_app", {"name": n}) for n in names]
    return None


async def run(p: dict[str, Any], ctx: base.Context) -> list[tuple[str, str]]:
    """Run each step; a failed step is reported and the chain goes on."""
    results: list[tuple[str, str]] = []
    for step in p.get("steps", []):
        t = base.REGISTRY.get(step.get("tool", ""))
        if t is None:
            results.append((step.get("tool", "?"), "немає такої дії"))
            continue
        if base.level_for(t, dict(step.get("args", {}))) == base.ALWAYS:
            results.append((t.name, "пропущено: потребує окремого дозволу"))
            continue
        try:
            out = await base.run(t, dict(step.get("args", {})), ctx)
            results.append((t.name, str(out)[:200]))
        except Exception as e:  # noqa: BLE001
            results.append((t.name, f"помилка: {e}"))
    return results


STEPS_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "tool": {"type": "string", "description": "назва дії, напр. open_app, set_volume, close_app, open_url, play_youtube"},
    "args": {"type": "object", "description": "аргументи дії, напр. {\"name\": \"telegram\"}"},
}, "required": ["tool"]}}


@tool("save_protocol", "Створити або змінити протокол (ланцюжок дій, що потім працює без ШІ за фразою).",
      {"name": {"type": "string"}, "phrases": {"type": "array", "items": {"type": "string"}},
       "steps": STEPS_SCHEMA, "say": {"type": "string", "description": "що сказати після запуску"}},
      ["name", "steps"], level=FREE, timeout=5)
def save_protocol(name: str, steps: list, phrases: list | None = None, say: str = "") -> str:
    bad = [s.get("tool") for s in steps if s.get("tool") not in base.REGISTRY]
    if bad:
        raise ToolError("невідомі дії: " + ", ".join(map(str, bad)))
    items = [p for p in load() if p["name"].lower() != name.lower()]
    items.append({"name": name, "phrases": [x.lower() for x in (phrases or [])], "steps": steps, "say": say})
    save_all(items)
    return f"протокол «{name}» збережено, {len(steps)} дій"


@tool("list_protocols", "Показати протоколи людини.", {}, [], timeout=5)
def list_protocols() -> str:
    return "\n".join(f"{p['name']}: " + ", ".join(s["tool"] for s in p.get("steps", [])) for p in load()) or "немає"
