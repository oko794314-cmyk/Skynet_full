"""Windows: list, focus, minimize/maximize/close windows, show the desktop, type text, press hotkeys.

Plain Win32 through ctypes, no extra packages.
"""
from __future__ import annotations

import sys
import time

from .base import FREE, SESSION, ToolError, tool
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
    return [w for w in out if w[1] != "Program Manager"]


def match_window(name: str, wins: list[tuple[int, str, str]]) -> tuple[int, str, str] | None:
    want = spoken_to_app(name)
    keys = {want, want.translate(_TRANSLIT)}
    # Windows' own names for common built-ins
    extra = {"notepad": ["блокнот", "notepad"], "calculator": ["калькулятор", "calculator"],
             "chrome": ["chrome"], "explorer": ["провідник", "explorer"], "task manager": ["диспетчер задач", "task manager"]}
    for k in list(keys):
        keys.update(extra.get(k, []))
    for h, title, pname in wins:
        t, p = title.lower(), pname.lower().removesuffix(".exe")
        if any(k and (k in t or k == p or p.startswith(k.replace(" ", ""))) for k in keys):
            return h, title, pname
    return None


def wait_window(name: str, seconds: float = 8.0) -> tuple[int, str, str] | None:
    end = time.time() + seconds
    while True:
        w = match_window(name, windows())
        if w or time.time() > end:
            return w
        time.sleep(0.3)


def focus(hwnd: int) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW["restore"])
    # Windows only lets the foreground app take focus: a tap of Alt lifts that lock.
    _send([_key(VKEYS["alt"]), _key(VKEYS["alt"], True)])
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    time.sleep(0.25)


@tool("list_windows", "Показати відкриті вікна.", {}, [], timeout=10)
def list_windows() -> str:
    ws = windows()
    return "\n".join(f"{t}  [{p}]" for _, t, p in ws[:30]) or "немає вікон"


@tool("window", "Дія з вікнами: minimize_all (згорнути все / показати робочий стіл), restore_all, або для одного вікна: focus, minimize, maximize, restore, close.",
      {"action": {"type": "string", "enum": ["minimize_all", "restore_all", "focus", "minimize", "maximize", "restore", "close"]},
       "name": {"type": "string", "description": "назва програми чи частина заголовка вікна (для одного вікна)"}},
      ["action"], level=FREE, timeout=15)
def window(action: str, name: str = "") -> str:
    _need_win()
    if action in ("minimize_all", "restore_all"):
        # Win+D toggles the desktop; Win+M / Win+Shift+M is the explicit pair.
        keys = [VKEYS["win"], 0x4D] if action == "minimize_all" else [VKEYS["win"], VKEYS["shift"], 0x4D]
        _send([_key(k) for k in keys] + [_key(k, True) for k in reversed(keys)])
        time.sleep(0.3)
        if action == "minimize_all":
            for h, _, _ in windows():  # Win+M skips some windows: finish the rest by hand
                if not user32.IsIconic(h):
                    user32.ShowWindow(h, SW["minimize"])
        return "усі вікна згорнуто" if action == "minimize_all" else "вікна повернуто"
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


@tool("type_text", "Надрукувати текст у вікно програми (напр. Блокнот). Чекає, поки вікно відкриється. enter=true натискає Enter в кінці.",
      {"text": {"type": "string"}, "window": {"type": "string", "description": "назва програми/вікна, куди друкувати"},
       "enter": {"type": "boolean"}}, ["text", "window"], level=SESSION, timeout=30)
def type_text(text: str, window: str, enter: bool = False) -> str:
    _need_win()
    w = wait_window(window, 10)
    if not w:
        raise ToolError(f"не бачу вікна «{window}», спершу відкрий програму")
    h, title, _ = w
    focus(h)
    if user32.GetForegroundWindow() != h:
        time.sleep(0.4)
        focus(h)
        if user32.GetForegroundWindow() != h:
            raise ToolError(f"не вдалось перейти у вікно «{title}», текст не друкував")
    batch = []
    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            batch += [_key(VKEYS["enter"]), _key(VKEYS["enter"], True)]
            continue
        b = ch.encode("utf-16-le")
        for i in range(0, len(b), 2):
            code = int.from_bytes(b[i:i + 2], "little")
            batch += [_uni(code), _uni(code, True)]
    if enter:
        batch += [_key(VKEYS["enter"]), _key(VKEYS["enter"], True)]
    for i in range(0, len(batch), 200):
        if user32.GetForegroundWindow() != h:
            raise ToolError("вікно змінилось, зупинив друк")
        _send(batch[i:i + 200])
        time.sleep(0.02)
    return f"надрукував {len(text)} символів у «{title}»"


@tool("press_keys", "Натиснути комбінацію клавіш, напр. 'ctrl+s', 'alt+tab', 'win+d', 'ctrl+shift+esc'. window: куди (необов'язково).",
      {"keys": {"type": "string"}, "window": {"type": "string"}}, ["keys"], level=SESSION, timeout=15)
def press_keys(keys: str, window: str = "") -> str:
    _need_win()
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
    _send([_key(k) for k in vks] + [_key(k, True) for k in reversed(vks)])
    return f"натиснув {keys}"
