"""Long-term facts about the person: short lines in facts.json, shown to the model every time."""
from __future__ import annotations

import json
import threading

from . import config
from .tools.base import FREE, ToolError, section, tool

section(__name__, "memory")

_lock = threading.Lock()


def _path():
    return config.home() / "facts.json"


def facts() -> list[str]:
    p = _path()
    if not p.exists():
        return []
    try:
        return [str(x) for x in json.loads(p.read_text("utf-8"))][:40]
    except (OSError, ValueError):
        return []


def _save(items: list[str]) -> None:
    _path().write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")


@tool("remember", "Запам'ятати факт про людину надовго (улюблені сайти, місто, звички).",
      {"fact": {"type": "string"}}, ["fact"], level=FREE, timeout=5)
def remember(fact: str) -> str:
    fact = " ".join(fact.split())
    if len(fact) < 3:
        raise ToolError("порожній факт")
    with _lock:
        items = facts()
        if fact not in items:
            items.append(fact[:200])
            _save(items[-40:])
    return "запам'ятав"


@tool("forget", "Забути факт (за частиною тексту).", {"text": {"type": "string"}}, ["text"], level=FREE, timeout=5)
def forget(text: str) -> str:
    text = text.strip()
    if len(text) < 2:
        raise ToolError("скажи, що саме забути (хоч кілька літер)")  # "" would match and wipe every fact
    with _lock:
        items = facts()
        keep = [f for f in items if text.lower() not in f.lower()]
        _save(keep)
    return f"забув {len(items) - len(keep)}"
