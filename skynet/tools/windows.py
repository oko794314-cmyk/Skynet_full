"""Windows: list, focus, minimize/maximize/close windows, show the desktop, type text, press hotkeys.

Plain Win32 through ctypes, no extra packages.
"""
from __future__ import annotations

import re
import sys
import time

from .base import ALWAYS, FREE, SESSION, ToolError, check_stop, tool, section

section(__name__, "apps")
from .pc import _TRANSLIT, spoken_to_app

IS_WIN = sys.platform == "win32"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

KEYUP, UNICODE = 0x0002, 0x0004
VKEYS = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "printscreen": 0x2C, **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
SW = {"minimize": 6, "maximize": 3, "restore": 9}
_minimized: list[int] = []  # what minimize_all hid, so restore_all can bring exactly that back


# Windows that show keys, passwords or money: Skynet never focuses, clicks, types into or photographs them.
SENSITIVE = re.compile(r"api[ _-]?keys?|ключ|\.env\b|passw|парол|token|secret|bitwarden|1password|keepass|"
                       r"приват24|privat24|monobank|банк|bank|wallet|гаманець|seed", re.I)


def is_sensitive(title: str) -> bool:
    return bool(SENSITIVE.search(title or ""))


def fg_title() -> str:
    if not IS_WIN:
        return ""
    h = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def sensitive_rects() -> list[tuple[str, tuple[int, int, int, int]]]:
    """Every visible, not minimized window whose title shows keys, passwords or money, with its screen rectangle.
    Screenshots black these out: a .env window behind the calculator must not reach the model either."""
    if not IS_WIN:
        return []
    out: list[tuple[str, tuple[int, int, int, int]]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        title = _title(hwnd)
        if title and is_sensitive(title):
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)) and r.right > r.left and r.bottom > r.top:
                out.append((title, (r.left, r.top, r.right, r.bottom)))
        return True

    user32.EnumWindows(cb, 0)
    return out


def guard_foreground() -> None:
    t = fg_title()
    if is_sensitive(t):
        raise ToolError(f"на екрані особисте вікно «{t[:40]}» (ключі/паролі/гроші): його не чіпаю і не фотографую. "
                        "Не відкривай його; для інтернету є web_search і browser_open.")


def _need_win() -> None:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")


def _send(inputs: list) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _key(vk: int, up: bool = False):
    return INPUT(type=1, u=_U(ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYUP if up else 0, time=0, dwExtraInfo=0)))


def _uni(ch: int, up: bool = False):
    return INPUT(type=1, u=_U(ki=KEYBDINPUT(wVk=0, wScan=ch, dwFlags=UNICODE | (KEYUP if up else 0), time=0, dwExtraInfo=0)))


def windows() -> list[tuple[int, str, str]]:
    """Visible top-level windows: (handle, title, process name)."""
    _need_win()
    import psutil

    out: list[tuple[int, str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # skip owned popups
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            pname = psutil.Process(pid.value).name()
        except Exception:
            pname = ""
        if pname.lower() in ("textinputhost.exe", "applicationframehost.exe") and not title.strip():
            return True
        out.append((int(hwnd), title, pname))
        return True

    user32.EnumWindows(cb, 0)
    seen: set[str] = set()
    clean = []
    for w in out:
        if is_junk(w[1], w[2]) or w[1] in seen:
            continue
        seen.add(w[1])
        clean.append(w)
    return clean


JUNK_TITLES = ("program manager", "интерфейс ввода windows", "інтерфейс введення windows", "windows input experience",
               "nvidia geforce overlay", "microsoft text input application", "default ime", "msctfime ui")
JUNK_PROCS = ("textinputhost.exe", "nvidia overlay.exe", "shellexperiencehost.exe", "searchhost.exe",
              "startmenuexperiencehost.exe", "lockapp.exe")


def is_junk(title: str, pname: str) -> bool:
    return title.strip().lower() in JUNK_TITLES or pname.lower() in JUNK_PROCS


def match_window(name: str, wins: list[tuple[int, str, str]]) -> tuple[int, str, str] | None:
    want = spoken_to_app(name)
    keys = {want, want.translate(_TRANSLIT)}
    # Windows' own names for common built-ins
    extra = {"notepad": ["блокнот", "notepad"], "calculator": ["калькулятор", "calculator"],
             "chrome": ["chrome"], "explorer": ["провідник", "проводник", "explorer"], "task manager": ["диспетчер задач", "task manager"]}
    for k in list(keys):
        keys.update(extra.get(k, []))
    hits = []
    for h, title, pname in wins:
        t, p = title.lower(), pname.lower().removesuffix(".exe")
        if any(k and (k in t or k == p or p.startswith(k.replace(" ", ""))) for k in keys):
            hits.append((h, title, pname))
    # a fresh, unsaved window first (that is the one just opened), then the topmost one
    fresh = [w for w in hits if any(x in w[1].lower() for x in NEW_DOC)]
    return (fresh or hits or [None])[0]


def wait_window(name: str, seconds: float = 8.0) -> tuple[int, str, str] | None:
    end = time.time() + seconds
    while True:
        w = match_window(name, windows())
        if w or time.time() > end:
            return w
        time.sleep(0.3)


def focus(hwnd: int) -> None:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    if is_sensitive(buf.value):
        raise ToolError(f"«{buf.value[:40]}» це особисте вікно (ключі/паролі/гроші), його не чіпаю")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW["restore"])
    # Windows only lets the foreground app take focus; any key tap lifts that lock.
    # F24 and not Alt: Alt switches Win11 Notepad into its menu, and the typed letters become shortcuts.
    _send([_key(0x87), _key(0x87, True)])
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    time.sleep(0.25)


@tool("list_windows", "Показати відкриті вікна.", {}, [], timeout=10)
def list_windows() -> str:
    ws = windows()
    return "\n".join(f"{t}  [{p}]" for _, t, p in ws[:30]) or "немає вікон"


@tool("window", "Вікна: minimize_all (робочий стіл), restore_all, або для одного вікна focus, minimize, maximize, restore, close.",
      {"action": {"type": "string", "enum": ["minimize_all", "restore_all", "focus", "minimize", "maximize", "restore", "close"]},
       "name": {"type": "string", "description": "назва програми чи частина заголовка вікна (для одного вікна)"}},
      ["action"], level=FREE, timeout=15)
def window(action: str, name: str = "") -> str:
    _need_win()
    if action in ("minimize_all", "restore_all"):
        # Win+D toggles the desktop; Win+M / Win+Shift+M is the explicit pair.
        keys = [VKEYS["win"], 0x4D]
        if action == "minimize_all":
            _minimized.clear()
            for h, _, _ in windows():
                if not user32.IsIconic(h):
                    _minimized.append(h)
            _send([_key(k) for k in keys] + [_key(k, True) for k in reversed(keys)])
            time.sleep(0.3)
            for h in _minimized:  # Win+M skips some windows: finish the rest by hand
                if not user32.IsIconic(h):
                    user32.ShowWindow(h, SW["minimize"])
            return f"згорнуто вікон: {len(_minimized)}"
        restored = 0
        for h in reversed(_minimized):
            if user32.IsWindow(h) and user32.IsIconic(h):
                user32.ShowWindow(h, SW["restore"])
                restored += 1
        _minimized.clear()
        return f"повернуто вікон: {restored}"
    if not name:
        raise ToolError("скажи, яке вікно")
    w = wait_window(name, 3)
    if not w:
        raise ToolError(f"не бачу вікна «{name}»")
    h, title, _ = w
    if action == "focus":
        focus(h)
    elif action == "close":
        user32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE: the app may still ask to save
    else:
        user32.ShowWindow(h, SW[action])
    return f"{action}: {title}"


NEW_DOC = ("без имени", "без імені", "untitled", "безымянный", "новий документ", "new document")


def _clip_get() -> str | None:
    CF_UNICODETEXT = 13
    for _ in range(10):  # clipboard history or another app may hold it for a moment right after a write
        if user32.OpenClipboard(0):
            break
        time.sleep(0.05)
    else:
        return None
    try:
        kernel32.GlobalLock.restype = ctypes.c_void_p
        user32.GetClipboardData.restype = ctypes.c_void_p
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        ptr = kernel32.GlobalLock(ctypes.c_void_p(h))
        try:
            return ctypes.wstring_at(ptr) if ptr else None
        finally:
            kernel32.GlobalUnlock(ctypes.c_void_p(h))
    finally:
        user32.CloseClipboard()


def _clip_set(text: str) -> bool:
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    data = (text + "\0").encode("utf-16-le")
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    for _ in range(10):
        if user32.OpenClipboard(0):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = kernel32.GlobalLock(ctypes.c_void_p(h))
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(ctypes.c_void_p(h))
        user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        return bool(user32.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(h)))
    finally:
        user32.CloseClipboard()


def _title(h: int) -> str:
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def _combo(*vks: int) -> None:
    _send([_key(k) for k in vks] + [_key(k, True) for k in reversed(vks)])


def _danger_type_text(args: dict) -> str | None:
    from .screen import MESSENGERS

    return ALWAYS if args.get("enter") and MESSENGERS.search(str(args.get("window", ""))) else None


@tool("type_text", "Надрукувати текст у вікно програми (напр. Блокнот), сам чекає вікно. enter=true: Enter в кінці.",
      {"text": {"type": "string"}, "window": {"type": "string", "description": "назва програми/вікна, куди друкувати"},
       "enter": {"type": "boolean"}}, ["text", "window"], level=SESSION, timeout=30, danger=_danger_type_text)
def type_text(text: str, window: str, enter: bool = False) -> str:
    _need_win()
    w = wait_window(window, 10)
    if not w:
        raise ToolError(f"не бачу вікна «{window}», спершу відкрий програму")
    h, title, pname = w
    check_stop()
    focus(h)
    if user32.GetForegroundWindow() != h:
        time.sleep(0.4)
        focus(h)
        if user32.GetForegroundWindow() != h:
            raise ToolError(f"не вдалось перейти у вікно «{title}», текст не друкував")
    # Never write into someone's saved file: in Notepad open a fresh tab first.
    if pname.lower().startswith("notepad") and not any(x in title.lower() for x in NEW_DOC):
        _combo(VKEYS["ctrl"], ord("N"))
        time.sleep(0.6)
        h = user32.GetForegroundWindow()
        if not any(x in _title(h).lower() for x in NEW_DOC):
            raise ToolError("не вдалось відкрити нову вкладку Блокнота, текст не друкував")
    from .screen import focused_is_password, remember_window

    if focused_is_password():
        raise ToolError("курсор у полі пароля: пароль вводить людина сама, Скайнет його не друкує")
    # Paste through the clipboard: letter-by-letter typing loses characters in Win11 apps.
    old = _clip_get()
    if not _clip_set(text.replace("\r\n", "\n").replace("\n", "\r\n")):
        raise ToolError("буфер обміну зайнятий, спробуй ще раз")
    try:
        if user32.GetForegroundWindow() != h:
            raise ToolError("вікно змінилось, текст не друкував")
        _combo(VKEYS["ctrl"], ord("V"))
        time.sleep(0.25)
        if enter:
            _combo(VKEYS["enter"])
    finally:
        time.sleep(0.1)
        if old is not None:
            _clip_set(old)
    remember_window()
    return f"надрукував {len(text)} символів у «{_title(h) or title}»"


def _danger_keys(args: dict) -> str | None:
    """Enter in a messenger sends; Delete in Explorer deletes files: both always ask."""
    keys = str(args.get("keys", "")).lower().replace(" ", "").split("+")
    title = str(args.get("window") or "") or fg_title()
    from .screen import MESSENGERS

    if "enter" in keys and MESSENGERS.search(title):
        return ALWAYS
    if ("delete" in keys or "del" in keys) and ("shift" in keys or re.search(r"провідник|explorer|проводник", title, re.I)
                                                 or "\\" in title or ":\\" in title):
        return ALWAYS
    return None


@tool("press_keys", "Натиснути комбінацію клавіш, напр. 'ctrl+s', 'alt+tab', 'win+d', 'ctrl+shift+esc', 'enter', 'f5'. window: куди (необов'язково).",
      {"keys": {"type": "string"}, "window": {"type": "string"}}, ["keys"], level=SESSION, timeout=15, danger=_danger_keys)
def press_keys(keys: str, window: str = "") -> str:
    _need_win()
    from .screen import check_lock, stop_if_corner

    stop_if_corner()
    vks = []
    for part in keys.lower().replace(" ", "").split("+"):
        if part in VKEYS:
            vks.append(VKEYS[part])
        elif len(part) == 1 and part.isalnum():
            vks.append(ord(part.upper()))
        else:
            raise ToolError(f"невідома клавіша {part}")
    if window:
        w = wait_window(window, 5)
        if not w:
            raise ToolError(f"не бачу вікна «{window}»")
        focus(w[0])
        from .screen import remember_window

        remember_window()  # Skynet chose this window itself
    else:
        check_lock()
    guard_foreground()
    _send([_key(k) for k in vks] + [_key(k, True) for k in reversed(vks)])
    return f"натиснув {keys}"
