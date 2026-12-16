"""File tools: find, list, open, read, write, copy, move, delete to the Recycle Bin, zip, disk space, downloads.

Safety rules, checked here and never left to the model:
- deleting always asks, and goes to the Recycle Bin (Windows) or Skynet's own trash, never gone for good;
- overwriting an existing file always asks;
- the system folders, a drive root and the person's main folders themselves are never moved or deleted;
- opening a program file (.exe, .bat…) asks once per session.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .base import ALWAYS, FREE, SESSION, Context, ToolError, section, tool

section(__name__, "files")

IS_WIN = sys.platform == "win32"
SKIP_DIRS = {"node_modules", ".git", "__pycache__", "AppData", "$Recycle.Bin", ".venv", "venv", "site-packages"}
RUNNABLE = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".scr", ".com", ".reg", ".hta", ".cpl"}

SHORTCUTS = {"робочий стіл": "Desktop", "рабочий стол": "Desktop", "desktop": "Desktop", "стіл": "Desktop",
             "документи": "Documents", "documents": "Documents", "мої документи": "Documents",
             "завантаження": "Downloads", "загрузки": "Downloads", "downloads": "Downloads",
             "музика": "Music", "music": "Music", "відео": "Videos", "videos": "Videos",
             "картинки": "Pictures", "зображення": "Pictures", "фото": "Pictures", "pictures": "Pictures"}


def user_folders() -> list[Path]:
    h = Path.home()
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive"]
    out = [h / n for n in names if (h / n).exists()]
    return out or [h]


def work_dir() -> Path:
    from .. import config

    return config.documents_dir()


def _expand(path: str) -> Path:
    """A spoken folder name, ~, %VAR% or a path. A bare relative path lands in Documents/Skynet, never the app folder."""
    raw = (path or "").strip().strip('"').strip("'")
    low = raw.lower().rstrip("\\/")
    if low in SHORTCUTS:
        return Path.home() / SHORTCUTS[low]
    # «Завантаження/фото.jpg»: a spoken folder at the start of a relative path
    parts = re.split(r"[\\/]", raw, maxsplit=1)
    if len(parts) == 2 and parts[0].lower() in SHORTCUTS:
        return Path.home() / SHORTCUTS[parts[0].lower()] / parts[1]
    p = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not p.is_absolute() and not raw.startswith("~"):
        p = work_dir() / p
    return p


def _protected(p: Path) -> str | None:
    """Why this path must never be moved or deleted, or None."""
    try:
        r = p.resolve()
    except OSError:
        r = p
    home = Path.home().resolve()
    if r == Path(r.anchor) or len(r.parts) <= 1:
        return "це корінь диска"
    if r == home or r in {f.resolve() for f in user_folders()} or r == home / "OneDrive":
        return "це основна тека людини"
    sysroots = [os.environ.get(k) for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")]
    sysroots += ["C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)"] if IS_WIN else ["/usr", "/bin", "/etc", "/boot", "/lib", "/sbin", "/var", "/sys", "/proc"]
    for s in sysroots:
        if not s:
            continue
        sp = Path(s)
        if r == sp or sp in r.parents:
            return "це системна тека"
    if home / "AppData" in r.parents or r == home / "AppData":
        return "це службові дані програм"
    from .. import config

    skynet = config.home().resolve()
    if r == skynet or skynet in r.parents:
        return "це дані самого Скайнета"
    return None


def _human(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if abs(n) < 1024 or unit == "ТБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"


def _must_exist(p: Path) -> None:
    if not p.exists():
        raise ToolError(f"немає такого шляху: {p}")


# ---- finding and reading ------------------------------------------------------

@tool("find_files", "Знайти файли чи теки за частиною назви (у Робочому столі, Документах, Завантаженнях тощо).",
      {"query": {"type": "string", "description": "частина назви"},
       "folder": {"type": "string", "description": "де шукати (необов'язково)"}}, ["query"], timeout=25)
def find_files(query: str, folder: str = "") -> str:
    query = query.strip("*? ")
    if not query:
        raise ToolError("порожній запит: щоб побачити вміст теки, клич list_folder")
    roots = [_expand(folder)] if folder else user_folders()
    for r in roots:
        if folder and not r.is_dir():
            raise ToolError(f"немає такої теки: {r}")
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
        if len(hits) >= 30 or time.time() > deadline:
            break
    if not hits:
        return f"нічого не знайшов за «{query}»"

    def mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0

    hits.sort(key=mtime, reverse=True)
    return "\n".join(str(p) for p in hits[:15])


@tool("list_folder", "Показати, що лежить у теці (теки й файли, новіші зверху). Можна назвою: Завантаження, Документи, Робочий стіл.",
      {"folder": {"type": "string"}}, ["folder"], timeout=15)
def list_folder(folder: str) -> str:
    p = _expand(folder)
    if not p.is_dir():
        raise ToolError(f"немає такої теки: {p}")
    entries = []
    try:
        items = list(p.iterdir())
    except PermissionError:
        raise ToolError(f"немає доступу до теки {p}") from None
    for e in items:
        try:
            entries.append((e.stat().st_mtime, e))
        except OSError:
            continue
    entries.sort(key=lambda x: x[0], reverse=True)
    dirs = [e.name for _, e in entries if e.is_dir()]
    files = [e.name for _, e in entries if e.is_file()]
    out = [f"{p}: тек {len(dirs)}, файлів {len(files)}"]
    if dirs:
        out.append("Теки: " + ", ".join(dirs[:60]) + (" …" if len(dirs) > 60 else ""))
    if files:
        out.append("Файли: " + ", ".join(files[:60]) + (" …" if len(files) > 60 else ""))
    return "\n".join(out)


def _open_danger(args: dict[str, Any]) -> str | None:
    p = str(args.get("path", "")).lower()
    return SESSION if any(p.endswith(s) for s in RUNNABLE) else None


@tool("open_path", "Відкрити файл чи теку в програмі за замовчуванням.",
      {"path": {"type": "string"}}, ["path"], timeout=10, danger=_open_danger)
def open_path(path: str) -> str:
    p = _expand(path)
    _must_exist(p)
    if IS_WIN:
        os.startfile(str(p))  # type: ignore[attr-defined]
    else:
        opener = shutil.which("xdg-open") or shutil.which("open")
        if not opener:
            raise ToolError("немає програми, щоб відкрити файл")
        subprocess.Popen([opener, str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"відкрито {p}"


def read_any(p: Path, limit: int = 8000) -> str:
    suf = p.suffix.lower()
    if suf == ".docx":
        import docx

        d = docx.Document(str(p))
        parts = [par.text for par in d.paragraphs]
        for t in d.tables[:5]:
            for row in t.rows:
                parts.append("\t".join(c.text for c in row.cells))
        text = "\n".join(parts)
    elif suf in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        rows = []
        for ws in wb.worksheets[:3]:
            rows.append(f"# {ws.title}")
            for r in ws.iter_rows(max_row=200, values_only=True):
                rows.append("\t".join("" if v is None else str(v) for v in r))
        wb.close()
        text = "\n".join(rows)
    elif suf == ".pptx":
        from pptx import Presentation

        rows = []
        for i, slide in enumerate(Presentation(str(p)).slides, 1):
            rows.append(f"# Слайд {i}")
            for sh in slide.shapes:
                if sh.has_text_frame and sh.text_frame.text.strip():
                    rows.append(sh.text_frame.text.strip())
        text = "\n".join(rows)
    elif suf == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ToolError("для PDF потрібен пакет pypdf (запусти update.bat)") from None
        reader = PdfReader(str(p))
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:30])
        if not text.strip():
            raise ToolError("у PDF немає тексту (це скан-картинки)")
    else:
        if p.stat().st_size > 20_000_000:
            raise ToolError(f"файл завеликий для читання ({_human(p.stat().st_size)})")
        data = p.read_bytes()
        if b"\0" in data[:4096]:
            raise ToolError(f"це не текстовий файл ({p.suffix or 'без розширення'})")
        for enc in ("utf-8-sig", "cp1251"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", errors="replace")
    return text[:limit] + ("\n…(обрізано)" if len(text) > limit else "")


@tool("read_file", "Прочитати текст файлу (txt, md, csv, docx, xlsx, pptx, pdf, код).",
      {"path": {"type": "string"}}, ["path"], timeout=20)
def read_file(path: str) -> str:
    p = _expand(path)
    if not p.is_file():
        raise ToolError(f"немає такого файлу: {p}")
    return read_any(p)


def _write_danger(args: dict[str, Any]) -> str | None:
    try:
        p = _expand(str(args.get("path", "")))
        if p.is_file() and p.stat().st_size > 0 and not args.get("append"):
            return ALWAYS  # overwriting someone's file loses what was there
    except OSError:
        pass
    return None


@tool("write_file", "Записати текст у файл (створює новий; append=true дописує в кінець). Перезапис наявного файлу питає людину.",
      {"path": {"type": "string"}, "text": {"type": "string"}, "append": {"type": "boolean"}},
      ["path", "text"], level=SESSION, timeout=10, danger=_write_danger)
def write_file(path: str, text: str, append: bool = False) -> str:
    p = _expand(path)
    if p.is_dir():
        raise ToolError(f"це тека, а не файл: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    if append:
        with p.open("a", encoding="utf-8") as f:
            f.write(text)
        return f"дописано в {p}"
    p.write_text(text, "utf-8")
    return f"записано {p}"


@tool("file_info", "Розмір, дати і тип файлу чи теки (для теки рахує загальний розмір).",
      {"path": {"type": "string"}}, ["path"], timeout=30)
def file_info(path: str) -> str:
    p = _expand(path)
    _must_exist(p)
    st = p.stat()
    when = lambda t: datetime.fromtimestamp(t).strftime("%d.%m.%Y %H:%M")  # noqa: E731
    if p.is_dir():
        total, count, cut = _folder_size(p, 20)
        return (f"Тека {p}\nРозмір: {_human(total)}{' (не все пораховано, тека величезна)' if cut else ''}, файлів: {count}\n"
                f"Змінено: {when(st.st_mtime)}")
    return (f"Файл {p}\nРозмір: {_human(st.st_size)}\nТип: {p.suffix or 'без розширення'}\n"
            f"Змінено: {when(st.st_mtime)}\nСтворено: {when(st.st_ctime)}")


def _folder_size(p: Path, seconds: float) -> tuple[int, int, bool]:
    total = count = 0
    deadline = time.time() + seconds
    for dirpath, dirnames, filenames in os.walk(p):
        for f in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
                count += 1
            except OSError:
                pass
        if time.time() > deadline:
            return total, count, True
    return total, count, False


# ---- changing files ------------------------------------------------------------

@tool("make_folder", "Створити теку (разом з потрібними батьківськими).",
      {"path": {"type": "string"}}, ["path"], level=SESSION, timeout=10)
def make_folder(path: str) -> str:
    p = _expand(path)
    if p.is_file():
        raise ToolError(f"там уже є файл: {p}")
    existed = p.is_dir()
    p.mkdir(parents=True, exist_ok=True)
    return f"тека вже була: {p}" if existed else f"створено теку {p}"


def _target(src: Path, dst: str) -> Path:
    d = _expand(dst)
    if d.is_dir():
        d = d / src.name
    return d


def _overwrite_danger(args: dict[str, Any]) -> str | None:
    try:
        src = _expand(str(args.get("source", "")))
        if src.exists() and _target(src, str(args.get("destination", ""))).exists():
            return ALWAYS
    except OSError:
        pass
    return None


def _check_copy(src: Path, dst: Path, overwrite: bool) -> None:
    _must_exist(src)
    if dst.resolve() == src.resolve():
        raise ToolError("джерело й ціль однакові")
    if src.is_dir() and (dst.resolve() == src.resolve() or src.resolve() in dst.resolve().parents):
        raise ToolError("не можна класти теку саму в себе")
    if dst.exists() and not overwrite:
        raise ToolError(f"там уже є {dst.name}; щоб замінити, overwrite=true")


@tool("copy_path", "Скопіювати файл чи теку. destination: тека (покласти туди) або новий шлях. Заміна наявного питає людину.",
      {"source": {"type": "string"}, "destination": {"type": "string"}, "overwrite": {"type": "boolean"}},
      ["source", "destination"], level=SESSION, timeout=300, danger=_overwrite_danger)
def copy_path(source: str, destination: str, overwrite: bool = False) -> str:
    src = _expand(source)
    dst = _target(src, destination) if src.exists() else _expand(destination)
    _check_copy(src, dst, overwrite)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        if dst.exists():
            _trash(dst)
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return f"скопійовано: {src} → {dst}"


@tool("move_path", "Перемістити або перейменувати файл чи теку. destination: тека або новий шлях/назва. Заміна наявного питає людину.",
      {"source": {"type": "string"}, "destination": {"type": "string"}, "overwrite": {"type": "boolean"}},
      ["source", "destination"], level=SESSION, timeout=300, danger=_overwrite_danger)
def move_path(source: str, destination: str, overwrite: bool = False) -> str:
    src = _expand(source)
    why = _protected(src) if src.exists() else None
    if why:
        raise ToolError(f"не переміщую {src}: {why}")
    d = destination.strip()
    # «перейменуй у звіт.docx»: a bare new name stays in the same folder
    if src.exists() and not re.search(r"[\\/]", d) and d.lower() not in SHORTCUTS and not _expand(d).is_dir():
        dst = src.with_name(d)
    else:
        dst = _target(src, destination) if src.exists() else _expand(destination)
    _check_copy(src, dst, overwrite)
    if dst.exists():
        _trash(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"переміщено: {src} → {dst}"


def _skynet_trash() -> Path:
    from .. import config

    d = config.home() / "trash"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _recycle_windows(p: Path) -> bool:
    """Send to the Windows Recycle Bin (can be restored from there)."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(p.resolve()) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
    return rc == 0 and not op.fAnyOperationsAborted and not p.exists()


def _trash(p: Path) -> str:
    if IS_WIN and _recycle_windows(p):
        return "у Кошик"
    dest = _skynet_trash() / f"{datetime.now():%Y%m%d-%H%M%S}-{p.name}"
    shutil.move(str(p), str(dest))
    return f"у смітник Скайнета ({dest})"


@tool("delete_path", "Видалити файл чи теку в Кошик (можна відновити). Завжди питає людину.",
      {"path": {"type": "string"}}, ["path"], level=ALWAYS, timeout=120)
def delete_path(path: str) -> str:
    p = _expand(path)
    _must_exist(p)
    why = _protected(p)
    if why:
        raise ToolError(f"не видаляю {p}: {why}")
    where = _trash(p)
    return f"видалено {where}: {p}"


# ---- archives -----------------------------------------------------------------

@tool("zip_files", "Запакувати файли й теки в .zip архів.",
      {"paths": {"type": "array", "items": {"type": "string"}, "maxItems": 200},
       "destination": {"type": "string", "description": "шлях до .zip (необов'язково)"}},
      ["paths"], level=SESSION, timeout=300)
def zip_files(paths: list, destination: str = "") -> str:
    srcs = [_expand(x) for x in paths if str(x).strip()]
    if not srcs:
        raise ToolError("немає що пакувати")
    for s in srcs:
        _must_exist(s)
    dst = _expand(destination) if destination else srcs[0].parent / f"{srcs[0].stem or 'архів'}.zip"
    if dst.is_dir():
        dst = dst / f"{srcs[0].stem or 'архів'}.zip"
    if dst.suffix.lower() != ".zip":
        dst = dst.with_suffix(".zip")
    if dst.exists():
        raise ToolError(f"архів уже є: {dst}; дай іншу назву")
    dst.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for s in srcs:
            if s.is_dir():
                for f in s.rglob("*"):
                    if f.is_file() and f.resolve() != dst.resolve():
                        z.write(f, Path(s.name) / f.relative_to(s))
                        n += 1
            else:
                z.write(s, s.name)
                n += 1
    return f"архів {dst}: {n} файлів, {_human(dst.stat().st_size)}"


@tool("unzip_file", "Розпакувати .zip архів у теку (за замовчуванням поруч, у теку з назвою архіву).",
      {"path": {"type": "string"}, "destination": {"type": "string"}}, ["path"], level=SESSION, timeout=300)
def unzip_file(path: str, destination: str = "") -> str:
    p = _expand(path)
    if not p.is_file():
        raise ToolError(f"немає такого файлу: {p}")
    if not zipfile.is_zipfile(p):
        raise ToolError("це не zip-архів (rar/7z поки не вмію)")
    dst = _expand(destination) if destination else p.with_suffix("")
    dst.mkdir(parents=True, exist_ok=True)
    root = dst.resolve()
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        for n in names:  # a crafted archive must not write outside the target folder
            target = (root / n).resolve()
            if target != root and root not in target.parents:
                raise ToolError(f"підозрілий архів: шлях «{n}» веде за межі теки, не розпаковую")
        total = sum(i.file_size for i in z.infolist())
        free = shutil.disk_usage(root).free
        if total > free:
            raise ToolError(f"мало місця: треба {_human(total)}, вільно {_human(free)}")
        z.extractall(root)
    return f"розпаковано {len(names)} у {dst}"


# ---- disk ---------------------------------------------------------------------

def _drives() -> list[str]:
    if IS_WIN:
        import string

        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return ["/"] + [str(Path.home())]


@tool("disk_space", "Скільки місця вільно на дисках.", {}, [], timeout=10)
def disk_space() -> str:
    out = []
    for d in _drives():
        try:
            u = shutil.disk_usage(d)
        except OSError:
            continue
        out.append(f"{d}  вільно {_human(u.free)} з {_human(u.total)} ({u.used * 100 // max(u.total, 1)}% зайнято)")
    return "\n".join(out) or "не бачу дисків"


@tool("largest_files", "Найбільші файли й теки (щоб звільнити місце). Нічого не видаляє.",
      {"folder": {"type": "string", "description": "де шукати; порожньо = основні теки людини"},
       "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, [], timeout=60)
def largest_files(folder: str = "", limit: int = 15) -> str:
    roots = [_expand(folder)] if folder else user_folders()
    for r in roots:
        if not r.is_dir():
            raise ToolError(f"немає такої теки: {r}")
    files: list[tuple[int, str]] = []
    dirs: dict[str, int] = {}
    deadline = time.time() + 40
    cut = False
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in ("$Recycle.Bin",)]
            top = Path(dirpath)
            try:
                rel = top.relative_to(root).parts
            except ValueError:
                rel = ()
            key = str(root / rel[0]) if rel else None
            for f in filenames:
                fp = os.path.join(dirpath, f)
                try:
                    size = os.lstat(fp).st_size
                except OSError:
                    continue
                files.append((size, fp))
                if key:
                    dirs[key] = dirs.get(key, 0) + size
            if time.time() > deadline:
                cut = True
                break
        if cut:
            break
    files.sort(reverse=True)
    out = ["Найбільші файли:"] + [f"{_human(s)}  {p}" for s, p in files[:limit]]
    big_dirs = sorted(dirs.items(), key=lambda x: -x[1])[: min(limit, 10)]
    if big_dirs:
        out += ["", "Найбільші теки:"] + [f"{_human(s)}  {p}" for p, s in big_dirs]
    if cut:
        out.append("(не все переглянуто: забагато файлів)")
    return "\n".join(out) if files else "файлів не знайшов"


# ---- downloads ----------------------------------------------------------------

def _safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:150] or "file"


@tool("download_file", "Завантажити файл з інтернету за посиланням (у Завантаження або вказану теку).",
      {"url": {"type": "string"}, "folder": {"type": "string"}, "name": {"type": "string", "description": "назва файлу (необов'язково)"}},
      ["url"], level=SESSION, timeout=900)
async def download_file(url: str, ctx: Context, folder: str = "", name: str = "") -> str:
    import httpx

    from .web import UA

    if not re.match(r"^https?://", url.strip()):
        raise ToolError("потрібне посилання http(s)://")
    d = _expand(folder) if folder else Path.home() / "Downloads"
    d.mkdir(parents=True, exist_ok=True)
    max_bytes = int(ctx.cfg.get("max_download_gb", 30) * 1024 ** 3)
    try:
        return await _download(url.strip(), d, name, max_bytes, ctx)
    except httpx.TimeoutException:
        raise ToolError("сервер перестав відповідати, завантаження зупинено") from None
    except httpx.HTTPError as e:
        raise ToolError(f"не вдалось завантажити: {type(e).__name__}") from None


async def _download(url: str, d: Path, name: str, max_bytes: int, ctx: Context) -> str:
    import httpx

    from .web import UA

    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=60), follow_redirects=True, headers={"User-Agent": UA}) as c:
        async with c.stream("GET", url) as r:
            if r.status_code >= 400:
                raise ToolError(f"сервер відповів {r.status_code}")
            fname = name
            if not fname:
                cd = r.headers.get("content-disposition", "")
                m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
                from urllib.parse import unquote, urlparse

                fname = unquote(m.group(1)) if m else unquote(Path(urlparse(str(r.url)).path).name)
            fname = _safe_name(fname)
            size = int(r.headers.get("content-length") or 0)
            if size and size > max_bytes:
                raise ToolError(f"файл завеликий: {_human(size)}")
            if size and size > shutil.disk_usage(d).free:
                raise ToolError(f"мало місця: файл {_human(size)}, вільно {_human(shutil.disk_usage(d).free)}")
            target = d / fname
            i = 1
            while target.exists():
                target = d / f"{Path(fname).stem} ({i}){Path(fname).suffix}"
                i += 1
            part = target.with_name(target.name + ".part")
            got = 0
            last = time.time()
            try:
                with part.open("wb") as f:
                    async for chunk in r.aiter_bytes(1 << 16):
                        if ctx.cancel.is_set():
                            raise ToolError("скасовано")
                        f.write(chunk)
                        got += len(chunk)
                        if got > max_bytes:
                            raise ToolError("файл завеликий, зупинив")
                        if ctx.emit and time.time() - last > 2:
                            last = time.time()
                            pct = f" {got * 100 // size}%" if size else ""
                            await ctx.emit({"type": "note", "text": f"Завантажую {fname}:{pct} {_human(got)}"})
                if size and got < size:
                    raise ToolError(f"зв'язок обірвався: отримано {_human(got)} з {_human(size)}")
                part.replace(target)
            finally:
                if part.exists():
                    part.unlink()
    return f"завантажено {target} ({_human(got)})"
