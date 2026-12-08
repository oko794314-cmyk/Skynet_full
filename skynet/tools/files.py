"""File tools: find, open, read, write."""
from __future__ import annotations

import os
import sys
import subprocess
import time
from pathlib import Path

from .base import FREE, SESSION, ToolError, tool

SKIP_DIRS = {"node_modules", ".git", "__pycache__", "AppData", "$Recycle.Bin", ".venv", "venv", "site-packages"}


def user_folders() -> list[Path]:
    h = Path.home()
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive"]
    out = [h / n for n in names if (h / n).exists()]
    return out or [h]


def _expand(path: str) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(path)))
    low = path.lower().strip()
    shortcuts = {"робочий стіл": "Desktop", "рабочий стол": "Desktop", "загрузки": "Downloads", "desktop": "Desktop", "документи": "Documents", "documents": "Documents",
                 "завантаження": "Downloads", "downloads": "Downloads", "музика": "Music", "відео": "Videos",
                 "картинки": "Pictures", "фото": "Pictures"}
    if low in shortcuts:
        return Path.home() / shortcuts[low]
    return p


@tool("find_files", "Знайти файли чи теки за частиною назви (у Робочому столі, Документах, Завантаженнях тощо).",
      {"query": {"type": "string", "description": "частина назви"},
       "folder": {"type": "string", "description": "де шукати (необов'язково)"}}, ["query"], timeout=25)
def find_files(query: str, folder: str = "") -> str:
    query = query.strip("*? ")
    if not query:
        raise ToolError("порожній запит: щоб побачити вміст теки, клич list_folder")
    roots = [_expand(folder)] if folder else user_folders()
    words = [w for w in query.lower().split() if w]
    hits: list[Path] = []
    deadline = time.time() + 15
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for name in dirnames + filenames:
                low = name.lower()
                if all(w in low for w in words):
                    hits.append(Path(dirpath) / name)
            if len(hits) >= 30 or time.time() > deadline:
                break
    if not hits:
        return f"нічого не знайшов за «{query}»"
    hits.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return "\n".join(str(p) for p in hits[:15])


@tool("list_folder", "Показати, що лежить у теці (теки й файли, новіші зверху). Можна назвою: Завантаження, Документи, Робочий стіл.",
      {"folder": {"type": "string"}}, ["folder"], timeout=15)
def list_folder(folder: str) -> str:
    p = _expand(folder)
    if not p.is_dir():
        raise ToolError(f"немає такої теки: {p}")
    entries = []
    for e in p.iterdir():
        try:
            entries.append((e.stat().st_mtime, e))
        except OSError:
            continue
    entries.sort(key=lambda x: x[0], reverse=True)
    dirs = [e.name for _, e in entries if e.is_dir()]
    files = [e.name for _, e in entries if e.is_file()]
    out = [f"{p}: тек {len(dirs)}, файлів {len(files)}"]
    if dirs:
        out.append("Теки: " + ", ".join(dirs[:60]))
    if files:
        out.append("Файли: " + ", ".join(files[:60]) + (" …" if len(files) > 60 else ""))
    return "\n".join(out)


@tool("open_path", "Відкрити файл чи теку в програмі за замовчуванням.",
      {"path": {"type": "string"}}, ["path"], timeout=10)
def open_path(path: str) -> str:
    p = _expand(path)
    if not p.exists():
        raise ToolError(f"немає такого шляху: {p}")
    if sys.platform == "win32":
        os.startfile(str(p))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(p)])
    return f"відкрито {p}"


@tool("read_file", "Прочитати текст файлу (txt, md, csv, docx, xlsx, код).",
      {"path": {"type": "string"}}, ["path"], timeout=15)
def read_file(path: str) -> str:
    p = _expand(path)
    if not p.is_file():
        raise ToolError(f"немає такого файлу: {p}")
    suf = p.suffix.lower()
    if suf == ".docx":
        import docx

        text = "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
    elif suf in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        rows = []
        for ws in wb.worksheets[:3]:
            rows.append(f"# {ws.title}")
            for r in ws.iter_rows(max_row=200, values_only=True):
                rows.append("\t".join("" if v is None else str(v) for v in r))
        text = "\n".join(rows)
    else:
        text = p.read_text("utf-8", errors="replace")
    return text[:8000] + ("\n…(обрізано)" if len(text) > 8000 else "")


@tool("write_file", "Записати текст у файл (створює або перезаписує).",
      {"path": {"type": "string"}, "text": {"type": "string"}}, ["path", "text"], level=SESSION, timeout=10)
def write_file(path: str, text: str) -> str:
    p = _expand(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")
    return f"записано {p}"
