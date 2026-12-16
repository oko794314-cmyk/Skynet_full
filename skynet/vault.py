"""Memory vault: plain Markdown notes in folders, like an Obsidian vault (it opens in Obsidian as is).

Why: a long chat makes a model slower and dumber, because the whole history is sent again on every call.
Skynet keeps only the last few turns in the chat and puts the rest here. For each new message it finds the
few notes that matter (by words, in the right folder) and shows just those lines to the model.

Folders:
  Людина/   who the person is, likes, sites, habits
  Проєкти/  long work: one note a project
  Знання/   how-tos that worked (which button, which site, which setting)
  Журнал/   one note a day: what was asked and what Skynet did (written automatically, no model call)
Головна.md links them, with [[wiki links]].
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .tools.base import FREE, ToolError, redact, section, tool

section(__name__, "memory")

FOLDERS = {"Людина": "хто людина, що любить, її сайти і звички",
           "Проєкти": "довгі справи, по нотатці на проєкт",
           "Знання": "як що робиться: кнопки, сайти, налаштування, що спрацювало",
           "Журнал": "що просили і що зроблено, по нотатці на день (пише Скайнет сам)"}
_lock = threading.Lock()
_WORD = re.compile(r"[\w'ʼ’-]{3,}", re.U)
STOP_WORDS = {"що", "щоб", "який", "яка", "яке", "які", "або", "для", "про", "але", "так", "тут", "там", "мені", "мене",
              "тобі", "його", "цей", "ця", "це", "ці", "the", "and", "for", "with", "будь", "ласка", "можеш", "зроби",
              "треба", "давай", "скайнет", "skynet", "будь-ласка", "мій", "моя", "моє", "мої", "свій", "своє"}


def root(cfg: dict[str, Any] | None = None) -> Path:
    cfg = cfg or config.load()
    import os

    if cfg.get("vault_dir"):
        p = Path(cfg["vault_dir"])
    elif os.environ.get("SKYNET_HOME"):  # tests and portable copies keep everything in one folder
        p = config.home() / "vault"
    else:
        p = config.documents_dir(cfg) / "Пам'ять"
    if not (p / "Головна.md").exists():
        p.mkdir(parents=True, exist_ok=True)
        for f in FOLDERS:
            (p / f).mkdir(exist_ok=True)
        lines = ["# Пам'ять Скайнета", "", "Звичайні нотатки Markdown: можна відкрити в Obsidian і правити руками.", ""]
        lines += [f"- [[{f}]]: {d}" for f, d in FOLDERS.items()]
        (p / "Головна.md").write_text("\n".join(lines) + "\n", "utf-8")
    return p


def safe_path(rel: str, cfg: dict[str, Any] | None = None) -> Path:
    """A note path inside the vault only, .md added; no way out with ../ or an absolute path."""
    base = root(cfg).resolve()
    rel = rel.strip().strip("/\\").replace("\\", "/")
    rel = re.sub(r"^\[\[|\]\]$", "", rel)
    if not rel:
        raise ToolError("порожній шлях нотатки")
    if not rel.lower().endswith(".md"):
        rel += ".md"
    p = (base / rel).resolve()
    if base not in p.parents and p != base:
        raise ToolError("нотатки живуть лише в теці пам'яті")
    return p


def stems(text: str) -> list[str]:
    """Rough Ukrainian-friendly stems: lower case, first 5 letters (так «фільм», «фільми», «фільмів» збігаються)."""
    out = []
    for w in _WORD.findall(text.lower()):
        w = w.strip("-'ʼ’")
        if len(w) < 3 or w in STOP_WORDS:
            continue
        out.append(w[:5])
    return out


def all_notes(folder: str = "", cfg: dict[str, Any] | None = None) -> list[Path]:
    base = root(cfg)
    start = safe_path(folder + "/x", cfg).parent if folder else base
    if not start.exists():
        return []
    return sorted(p for p in start.rglob("*.md") if p.name != "Головна.md")


def search(query: str, folder: str = "", k: int = 5, cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Notes ranked by shared word stems (title counts triple), newer notes slightly first."""
    want = set(stems(query))
    if not want:
        return []
    base = root(cfg)
    hits = []
    now = datetime.now().timestamp()
    for p in all_notes(folder, cfg):
        try:
            text = p.read_text("utf-8")
        except OSError:
            continue
        title = stems(p.stem)
        body = stems(text)
        counts: dict[str, int] = {}
        for s in body:
            if s in want:
                counts[s] = counts.get(s, 0) + 1
        score = sum(min(c, 5) for c in counts.values()) + 3 * len(want & set(title))
        if not score:
            continue
        score *= 1 + len(counts) / len(want)  # notes that match more of the words come first
        age_days = (now - p.stat().st_mtime) / 86400
        score *= 1.15 if age_days < 3 else 1.0
        hits.append({"path": p.relative_to(base).as_posix(), "score": round(score, 2),
                     "snippet": snippet(text, want)})
    hits.sort(key=lambda h: -h["score"])
    return hits[:k]


def snippet(text: str, want: set[str], width: int = 220) -> str:
    """The lines around the best matches, not the whole note."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    scored = sorted(((sum(1 for s in stems(ln) if s in want), i) for i, ln in enumerate(lines)), reverse=True)
    picked = sorted(i for sc, i in scored[:3] if sc)
    out = " … ".join(lines[i].strip() for i in picked) or (lines[0] if lines else "")
    return out[:width] + ("…" if len(out) > width else "")


def recall(text: str, cfg: dict[str, Any] | None = None, k: int = 3, min_score: float = 2.0) -> str:
    """A short «from memory» block for the model, or "". Today's journal is skipped: it is the chat itself."""
    today = f"Журнал/{datetime.now():%Y-%m-%d}.md"
    hits = [h for h in search(text, k=k + 1, cfg=cfg) if h["score"] >= min_score and h["path"] != today][:k]
    if not hits:
        return ""
    return "\n[З пам'яті (vault): " + " | ".join(f"{h['path'][:-3]}: {h['snippet']}" for h in hits) + "]"


def log_task(user_text: str, answer: str, tools: list[str], cfg: dict[str, Any] | None = None) -> None:
    """One line in today's journal note. No model call; secrets are masked."""
    if not user_text.strip():
        return
    p = root(cfg) / "Журнал" / f"{datetime.now():%Y-%m-%d}.md"
    used = ", ".join(dict.fromkeys(tools))[:200]
    line = (f"- {datetime.now():%H:%M} **Людина:** {redact(' '.join(user_text.split()))[:300]}"
            f" → **Скайнет:** {redact(' '.join(answer.split()))[:300] or '—'}" + (f" _(тулзи: {used})_" if used else ""))
    with _lock:
        new = not p.exists()
        with p.open("a", encoding="utf-8") as fh:
            if new:
                fh.write(f"# Журнал {datetime.now():%d.%m.%Y}\n\n[[Головна]]\n\n")
            fh.write(line + "\n")


def recent_journal(cfg: dict[str, Any] | None = None, lines: int = 6) -> str:
    """The last few journal lines: enough to answer «що ми робили?» after the chat window was trimmed."""
    d = root(cfg) / "Журнал"
    days = sorted(d.glob("*.md"))[-2:] if d.exists() else []
    out: list[str] = []
    for p in days:
        out += [ln for ln in p.read_text("utf-8").splitlines() if ln.startswith("- ")]
    return "\n".join(out[-lines:])


# ---- tools --------------------------------------------------------------------------

@tool("memory_search", "Знайти в пам'яті (нотатки Людина/Проєкти/Знання/Журнал): що людина казала раніше, як щось робилось. folder: де шукати (необов'язково).",
      {"query": {"type": "string"}, "folder": {"type": "string", "enum": [""] + list(FOLDERS)}}, ["query"], level=FREE, timeout=10)
def memory_search(query: str, folder: str = "") -> str:
    hits = search(query, folder, k=6)
    if not hits:
        return f"у пам'яті нічого про «{query}»"
    return "\n".join(f"{h['path']}: {h['snippet']}" for h in hits)


@tool("memory_read", "Прочитати одну нотатку пам'яті цілком (шлях з memory_search, напр. «Знання/Telegram»).",
      {"path": {"type": "string"}}, ["path"], level=FREE, timeout=10)
def memory_read(path: str) -> str:
    p = safe_path(path)
    if not p.exists():
        raise ToolError(f"немає нотатки {path}")
    return p.read_text("utf-8")[:6000]


@tool("memory_write", "Записати нотатку в пам'ять: path «Людина/…», «Проєкти/…» або «Знання/…»; коротко, можна [[посилання]].",
      {"path": {"type": "string"}, "text": {"type": "string", "maxLength": 8000}, "append": {"type": "boolean"}},
      ["path", "text"], level=FREE, timeout=10)
def memory_write(path: str, text: str, append: bool = True) -> str:
    p = safe_path(path)
    rel = p.relative_to(root().resolve()).as_posix()
    if rel.startswith("Журнал/"):
        raise ToolError("Журнал Скайнет пише сам; запиши в Людина, Проєкти або Знання")
    text = redact(text.strip())
    if not text:
        raise ToolError("порожня нотатка")
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        if append and p.exists():
            with p.open("a", encoding="utf-8") as fh:
                fh.write(("\n" if not p.read_text("utf-8").endswith("\n") else "") + text + "\n")
        else:
            p.write_text(f"# {p.stem}\n\n{text}\n", "utf-8")
    return f"записав у {rel}"


@tool("memory_list", "Список нотаток пам'яті в теці (Людина, Проєкти, Знання, Журнал).",
      {"folder": {"type": "string", "enum": [""] + list(FOLDERS)}}, [], level=FREE, timeout=10)
def memory_list(folder: str = "") -> str:
    base = root()
    notes = all_notes(folder)
    return "\n".join(p.relative_to(base).as_posix() for p in notes[-60:]) or "порожньо"
