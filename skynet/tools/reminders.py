"""Reminders and timers (kept in reminders.json, fired by the server while Skynet runs) and quick notes.

A reminder that came due while Skynet was closed fires as soon as it starts again, marked «пропущено».
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

from .base import FREE, ToolError, section, tool

section(__name__, "time")

_lock = threading.Lock()

UNITS = {"с": 1 / 60, "сек": 1 / 60, "секунд": 1 / 60, "хв": 1, "хвилин": 1, "хвилину": 1, "хвилини": 1, "min": 1,
         "мин": 1, "минут": 1, "год": 60, "годину": 60, "години": 60, "годин": 60, "h": 60, "час": 60, "часа": 60,
         "часов": 60, "день": 1440, "дні": 1440, "днів": 1440, "дня": 1440, "тиждень": 10080, "тижні": 10080}
WORDNUM = {"одну": 1, "один": 1, "одна": 1, "дві": 2, "два": 2, "три": 3, "чотири": 4, "пʼять": 5, "п'ять": 5,
           "десять": 10, "пів": 0.5, "півтори": 1.5, "п’ять": 5, "п'ятнадцять": 15, "двадцять": 20, "тридцять": 30}
WEEKDAYS = {"понеділок": 0, "вівторок": 1, "середу": 2, "середа": 2, "четвер": 3, "пʼятницю": 4, "п'ятницю": 4,
            "п’ятницю": 4, "суботу": 5, "субота": 5, "неділю": 6, "неділя": 6}
PARTS = {"ранку": 9, "зранку": 9, "вранці": 9, "вдень": 13, "обід": 13, "ввечері": 19, "вечора": 19, "ночі": 23}


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """«через 10 хвилин», «через півтори години», «о 18:30», «завтра о 9», «в пʼятницю о 10:15»,
    «20.12 о 14:00», «2026-12-20 10:00», «18:30». Raises ToolError when it cannot tell."""
    now = (now or datetime.now()).replace(microsecond=0)
    t = " ".join(text.lower().replace("’", "'").replace("ʼ", "'").split())
    t = re.sub(r"^(нагадай|нагадати|постав|таймер|будильник)\s+", "", t)

    m = re.search(r"\b(?:через|за|in)\s+(\d+(?:[.,]\d+)?|[а-яіїє']+)?\s*([а-яіїєa-z]+)", t)
    if m:
        num_raw, unit = m.group(1), m.group(2)
        if num_raw is None or num_raw in UNITS:  # «через годину», «через хвилину»
            unit = num_raw or unit
            num = 1.0
        elif re.fullmatch(r"\d+(?:[.,]\d+)?", num_raw):
            num = float(num_raw.replace(",", "."))
        elif num_raw in WORDNUM:
            num = float(WORDNUM[num_raw])
        else:
            num = None
        mult = next((v for k, v in sorted(UNITS.items(), key=lambda kv: -len(kv[0])) if unit.startswith(k)), None)
        if num is not None and mult is not None:
            if num_raw == "пів":
                num = 0.5
            return now + timedelta(minutes=num * mult)

    day = now.date()
    explicit_day = False
    if "післязавтра" in t:
        day, explicit_day = day + timedelta(days=2), True
    elif "завтра" in t:
        day, explicit_day = day + timedelta(days=1), True
    elif "сьогодні" in t:
        explicit_day = True
    for name, wd in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", t):
            delta = (wd - now.weekday()) % 7 or 7
            day, explicit_day = day + timedelta(days=delta), True
            break
    rest = t  # the text left for the time once a date is cut out
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        day, explicit_day = datetime(int(m[1]), int(m[2]), int(m[3])).date(), True
        rest = t.replace(m[0], " ")
    else:
        m = re.search(r"(?<!о )(?<!на )(?<!at )\b(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\b(?!\s*(?:год|:))", t)
        if m and not re.fullmatch(r"\d{1,2}\.\d{2}", t.strip()):
            y = int(m[3]) if m[3] else now.year
            y = y + 2000 if y < 100 else y
            try:
                day = datetime(y, int(m[2]), int(m[1])).date()
            except ValueError:
                raise ToolError(f"нема такої дати: {m[0]}") from None
            if not m[3] and day < now.date():
                day = day.replace(year=y + 1)
            explicit_day = True
            rest = t.replace(m[0], " ", 1)

    hh = mm = None
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", rest)
    if m:
        hh, mm = int(m[1]), int(m[2])
    else:
        m = re.search(r"(?:\bо|\bна|\bв|\bat)\s+(\d{1,2})(?:\s*(?:год|:00))?\b", rest)
        if m:
            hh, mm = int(m[1]), 0
    part = next((v for k, v in PARTS.items() if k in t), None)
    if hh is None and part is not None:
        hh, mm = part, 0
    if hh is not None and part is not None and hh < 12 and part >= 13 and part != 23:
        hh += 12  # «о 7 вечора»
    if hh is None:
        if explicit_day:
            hh, mm = 9, 0
        else:
            raise ToolError(f"не зрозумів час «{text}». Скажи: «через 10 хвилин», «о 18:30», «завтра о 9»")
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ToolError(f"нема такого часу: {hh}:{mm:02d}")
    when = datetime.combine(day, datetime.min.time()).replace(hour=hh, minute=mm)
    if when <= now and not explicit_day:
        when += timedelta(days=1)  # «о 7» when it is already 8: tomorrow
    if when <= now:
        raise ToolError(f"цей час уже минув: {when:%d.%m %H:%M}")
    return when


def _path() -> Path:
    from .. import config

    return config.home() / "reminders.json"


def load() -> list[dict[str, Any]]:
    p = _path()
    if not p.exists():
        return []
    try:
        items = json.loads(p.read_text("utf-8"))
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _save(items: list[dict[str, Any]]) -> None:
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(p)


def _say(when: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    if when.date() == now.date():
        d = "сьогодні"
    elif when.date() == (now + timedelta(days=1)).date():
        d = "завтра"
    else:
        d = when.strftime("%d.%m")
    left = when - now
    mins = int(left.total_seconds() // 60)
    rest = f"через {mins} хв" if mins < 60 else f"через {mins // 60} год {mins % 60} хв" if mins < 1440 else ""
    return f"{d} о {when:%H:%M}" + (f" ({rest})" if rest else "")


@tool("set_reminder", "Нагадування або таймер: when = «через 10 хвилин», «о 18:30», «завтра о 9», «в пʼятницю о 10». "
      "repeat: daily/weekly для повторів.",
      {"text": {"type": "string", "maxLength": 300, "description": "про що нагадати"},
       "when": {"type": "string"},
       "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly"]}},
      ["text", "when"], timeout=5)
def set_reminder(text: str, when: str, repeat: str = "none") -> str:
    due = parse_when(when)
    item = {"id": uuid.uuid4().hex[:6], "text": text.strip(), "due": due.isoformat(timespec="seconds"),
            "repeat": repeat, "created": datetime.now().isoformat(timespec="seconds")}
    with _lock:
        items = load()
        items.append(item)
        _save(items)
    rep = {"daily": ", щодня", "weekdays": ", у будні", "weekly": ", щотижня"}.get(repeat, "")
    return f"нагадаю {_say(due)}{rep}: {item['text']} (№{item['id']})"


@tool("list_reminders", "Показати заплановані нагадування.", {}, [], timeout=5)
def list_reminders() -> str:
    items = sorted(load(), key=lambda x: x["due"])
    if not items:
        return "нагадувань немає"
    return "\n".join(f"№{i['id']}: {_say(datetime.fromisoformat(i['due']))} — {i['text']}"
                     + (f" ({i['repeat']})" if i.get("repeat", "none") != "none" else "") for i in items)


@tool("cancel_reminder", "Скасувати нагадування за номером або частиною тексту (all=true: всі).",
      {"what": {"type": "string", "description": "номер або частина тексту"}, "all": {"type": "boolean"}}, [], timeout=5)
def cancel_reminder(what: str = "", all: bool = False) -> str:  # noqa: A002
    with _lock:
        items = load()
        if all:
            _save([])
            return f"скасовано всі ({len(items)})"
        w = what.strip().lstrip("№").lower()
        if not w:
            raise ToolError("скажи, яке нагадування (номер або текст)")
        keep = [i for i in items if not (i["id"] == w or w in i["text"].lower())]
        gone = len(items) - len(keep)
        if not gone:
            raise ToolError(f"не знайшов нагадування «{what}»")
        _save(keep)
    return f"скасовано {gone}"


def _next(due: datetime, repeat: str, now: datetime) -> datetime | None:
    step = {"daily": timedelta(days=1), "weekly": timedelta(days=7), "weekdays": timedelta(days=1)}.get(repeat)
    if not step:
        return None
    nxt = due
    while nxt <= now or (repeat == "weekdays" and nxt.weekday() >= 5):
        nxt += step
    return nxt


def take_due(now: datetime | None = None) -> list[dict[str, Any]]:
    """Reminders due now: removed (or moved to the next repeat) and returned with a «missed» mark."""
    now = now or datetime.now()
    fired = []
    with _lock:
        items = load()
        keep = []
        dropped = False
        for i in items:
            try:
                due = datetime.fromisoformat(i["due"])
            except (KeyError, ValueError, TypeError):
                dropped = True  # a broken line is dropped, not fired forever
                continue
            if due <= now:
                fired.append({**i, "missed": (now - due).total_seconds() > 120})
                nxt = _next(due, i.get("repeat", "none"), now)
                if nxt:
                    keep.append({**i, "due": nxt.isoformat(timespec="seconds")})
            else:
                keep.append(i)
        if fired or dropped:
            _save(keep)
    return fired


async def loop(fire: Callable[[dict[str, Any]], Awaitable[None]], every: float = 5.0) -> None:
    """Runs inside the server for as long as Skynet is open."""
    while True:
        try:
            for r in await asyncio.to_thread(take_due):
                await fire(r)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  a bad file must not stop reminders for good
            pass
        await asyncio.sleep(every)


# ---- notes --------------------------------------------------------------------

def notes_file() -> Path:
    from .. import config

    return config.documents_dir() / "Нотатки.md"


@tool("note", "Нотатки людини (файл Документи/Skynet/Нотатки.md): action=add записати, list останні, search знайти.",
      {"action": {"type": "string", "enum": ["add", "list", "search"]}, "text": {"type": "string", "maxLength": 5000}},
      ["action"], timeout=5, category="memory")
def note(action: str, text: str = "") -> str:
    f = notes_file()
    if action == "add":
        if not text.strip():
            raise ToolError("порожня нотатка")
        with _lock, f.open("a", encoding="utf-8") as fh:
            fh.write(f"- {datetime.now():%d.%m.%Y %H:%M} — {text.strip()}\n")
        return f"записав у нотатки ({f.name})"
    lines = f.read_text("utf-8").splitlines() if f.exists() else []
    lines = [ln for ln in lines if ln.strip()]
    if action == "search":
        if not text.strip():
            raise ToolError("що шукати?")
        words = text.lower().split()
        lines = [ln for ln in lines if all(w in ln.lower() for w in words)]
        return "\n".join(lines[-15:]) or f"нічого не знайшов за «{text}»"
    return "\n".join(lines[-15:]) or "нотаток ще немає"
