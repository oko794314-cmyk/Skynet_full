"""PC tools: launch and close programs, volume, media keys, open links and files."""
from __future__ import annotations

import difflib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .base import FREE, SESSION, ToolError, tool, section

section(__name__, "apps")

IS_WIN = sys.platform == "win32"

# Common spoken names -> what the program is called in the Start menu.
ALIASES = {
    "телеграм": "telegram", "телега": "telegram", "тг": "telegram",
    "хром": "chrome", "гугл хром": "chrome", "браузер": "chrome",
    "діскорд": "discord", "дискорд": "discord", "дс": "discord",
    "стім": "steam", "стим": "steam",
    "ворд": "word", "ексель": "excel", "ексел": "excel", "павер поінт": "powerpoint", "поверпоінт": "powerpoint",
    "спотіфай": "spotify", "спотифай": "spotify",
    "блокнот": "notepad", "калькулятор": "calculator", "провідник": "explorer",
    "вс код": "visual studio code", "вскод": "visual studio code", "vs code": "visual studio code", "vscode": "visual studio code",
    "обс": "obs studio", "зум": "zoom", "вайбер": "viber", "ютуб": "youtube",
    "налаштування": "settings", "диспетчер задач": "task manager",
}
BUILTIN = {"notepad": "notepad.exe", "calculator": "calc.exe", "explorer": "explorer.exe",
           "task manager": "taskmgr.exe", "settings": "ms-settings:", "paint": "mspaint.exe"}

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ie", "ж": "zh", "з": "z",
    "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh",
    "щ": "shch", "ь": "", "ю": "iu", "я": "ia", "ы": "y", "э": "e", "ё": "e", "ъ": "",
})


def norm(name: str) -> str:
    n = name.lower().strip().replace("’", "'")
    for suffix in (".lnk", ".url", ".exe"):
        if n.endswith(suffix):
            n = n[: -len(suffix)]
    return " ".join(n.split())


def spoken_to_app(name: str) -> str:
    n = norm(name)
    return ALIASES.get(n, n)


# ---- Start menu index -------------------------------------------------------

_index: dict[str, str] = {}
_index_time = 0.0


def _shortcut_dirs() -> list[Path]:
    env = os.environ
    dirs = []
    for base in (env.get("APPDATA"), env.get("PROGRAMDATA")):
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    dirs.append(Path.home() / "Desktop")
    if env.get("PUBLIC"):
        dirs.append(Path(env["PUBLIC"]) / "Desktop")
    return [d for d in dirs if d.exists()]


def _start_apps() -> dict[str, str]:
    """Store/UWP apps from Get-StartApps: name -> 'shell:AppsFolder\\<id>'."""
    if not IS_WIN:
        return {}
    try:
        # Without UTF-8 output, Cyrillic names («Калькулятор», «Блокнот») arrive garbled.
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True, timeout=8, creationflags=0x08000000,
        ).stdout.decode("utf-8", errors="replace")
        items = json.loads(out or "[]")
        if isinstance(items, dict):
            items = [items]
        return {norm(i["Name"]): "shell:AppsFolder\\" + i["AppID"] for i in items if i.get("Name") and i.get("AppID")}
    except Exception:
        return {}


def app_index(refresh: bool = False) -> dict[str, str]:
    global _index, _index_time
    if _index and not refresh and time.time() - _index_time < 600:
        return _index
    idx: dict[str, str] = dict(_start_apps())
    for d in _shortcut_dirs():
        for p in d.rglob("*"):
            if p.suffix.lower() in (".lnk", ".url"):
                n = norm(p.name)
                if "uninstall" in n or "видал" in n:
                    continue
                idx.setdefault(n, str(p))
    _index, _index_time = idx, time.time()
    return idx


def find_app(name: str, index: dict[str, str] | None = None) -> tuple[str, str] | None:
    """Best match for a spoken program name: (display name, target)."""
    raw = norm(name)
    want = spoken_to_app(name)
    idx = index if index is not None else app_index()
    if not idx:
        return None
    # the raw name first: Windows in Ukrainian calls Notepad «Блокнот»
    variants = list(dict.fromkeys([raw, want, want.translate(_TRANSLIT), raw.translate(_TRANSLIT)]))
    for v in variants:
        if v in idx:
            return v, idx[v]
    # starts-with / contains, preferring the shortest name ("telegram" over "telegram desktop uninstall")
    for v in variants:
        hits = [k for k in idx if k.startswith(v)] or [k for k in idx if v in k]
        if hits:
            k = min(hits, key=len)
            return k, idx[k]
    for v in variants:
        close = difflib.get_close_matches(v, list(idx), n=1, cutoff=0.75)
        if close:
            return close[0], idx[close[0]]
    return None


def _launch(target: str) -> None:
    if target.startswith("shell:AppsFolder"):
        subprocess.Popen(["explorer.exe", target])
    elif IS_WIN:
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target])


@tool("open_app", "Відкрити програму на ПК за назвою (Telegram, Chrome, Steam, Word…).",
      {"name": {"type": "string", "description": "назва програми"}}, ["name"], level=FREE, timeout=15)
def open_app(name: str) -> str:
    hit = find_app(name)
    if hit:
        _launch(hit[1])
        return f"відкрито: {hit[0]}" + _ready(name, hit[0])
    builtin = BUILTIN.get(spoken_to_app(name))
    if builtin:
        _launch(builtin)
        return f"відкрито: {name}" + _ready(name, name)
    raise ToolError(f"не знайшов програму «{name}» у меню Пуск")


def _bring_front(windows, w) -> str:
    """Windows may keep another app in front (focus-steal lock): bring the new window forward and say honestly."""
    try:
        windows.focus(w[0])
        if windows.user32.GetForegroundWindow() != w[0]:
            time.sleep(0.4)
            windows.focus(w[0])
    except Exception:  # noqa: BLE001
        pass
    if windows.user32.GetForegroundWindow() == w[0]:
        from .screen import remember_window

        remember_window()
        return f" (вікно «{w[1][:50]}» спереду, готове)"
    return f" (вікно «{w[1][:50]}» є, але НЕ спереду: зроби window action=focus, потім подивись)"


def _ready(name: str, label: str) -> str:
    """Waits (up to 8 s) for the program's window, so the next click or typing does not hit the old window."""
    if sys.platform != "win32":
        return ""
    try:
        from . import windows

        for want in (name, label):
            w = windows.wait_window(want, 8 if want == name else 1)
            if w:
                if windows.is_sensitive(w[1]):
                    # e.g. Win11 Notepad restores yesterday's tabs and a .env with keys comes up: hide it, never read it
                    windows.user32.ShowWindow(w[0], windows.SW["minimize"])
                    return (f" (програма відновила особисте вікно «{w[1][:30]}» з ключами/паролями: я його згорнув і не "
                            "дивився; для роботи відкрий нове вікно, напр. press_keys ctrl+n після focus, або скажи людині)")
                return _bring_front(windows, w)
    except Exception:  # noqa: BLE001
        return ""
    return " (вікна ще не видно: перевір через wait або list_windows)"


def _proc_names(name: str) -> set[str]:
    want = spoken_to_app(name)
    names = {want, want.translate(_TRANSLIT), want.replace(" ", "")}
    return {n for n in names if n}


@tool("close_app", "Закрити програму за назвою.",
      {"name": {"type": "string", "description": "назва програми"}}, ["name"], level=SESSION, timeout=10)
def close_app(name: str) -> str:
    import psutil

    from .sysinfo import PROTECTED_PROCS

    wants = _proc_names(name)
    if not any(len(w) >= 3 for w in wants):
        raise ToolError("назва закоротка, напиши повну назву програми")
    closed = set()
    me = {os.getpid(), os.getppid()}
    for p in psutil.process_iter(["name"]):
        raw = (p.info.get("name") or "").lower()
        pname = norm(raw)
        # «chrome» closes chrome.exe, never csrss.exe because it starts with «c»
        if not any(len(w) >= 3 and (pname == w or pname.startswith(w)) for w in wants):
            continue
        if raw in PROTECTED_PROCS or pname + ".exe" in PROTECTED_PROCS or p.pid in me:
            continue
        try:
            p.terminate()
            closed.add(pname)
        except Exception:
            pass
    if not closed:
        return f"«{name}» не запущено"
    return "закрито: " + ", ".join(sorted(closed))


# ---- Volume and media --------------------------------------------------------

def _endpoint():
    from ctypes import POINTER, cast

    from comtypes import CLSCTX_ALL  # type: ignore
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore

    dev = AudioUtilities.GetSpeakers()
    if hasattr(dev, "EndpointVolume"):  # pycaw 2025+: a wrapper object with the interface ready
        return dev.EndpointVolume
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))


@tool("set_volume", "Поставити гучність системи у відсотках (0–100).",
      {"percent": {"type": "integer", "description": "0–100"}}, ["percent"], level=FREE, timeout=5, category="media")
def set_volume(percent: int) -> str:
    if not IS_WIN:
        raise ToolError("гучність працює лише на Windows")
    p = max(0, min(100, int(percent)))
    import comtypes  # type: ignore

    comtypes.CoInitialize()
    try:
        vol = _endpoint()
        vol.SetMute(0, None)
        vol.SetMasterVolumeLevelScalar(p / 100, None)
    finally:
        comtypes.CoUninitialize()
    return f"гучність {p}%"


VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2, "mute": 0xAD,
      "volume_up": 0xAF, "volume_down": 0xAE}


@tool("media_key", "Медіа-клавіша: пауза/продовжити, наступний, попередній трек, вимкнути звук.",
      {"action": {"type": "string", "enum": list(VK)}}, ["action"], level=FREE, timeout=5, category="media")
def media_key(action: str) -> str:
    if not IS_WIN:
        raise ToolError("медіа-клавіші працюють лише на Windows")
    import ctypes

    vk = VK[action]
    ctypes.windll.user32.keybd_event(vk, 0, 0, 0)  # type: ignore[attr-defined]
    ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # type: ignore[attr-defined]
    return f"натиснув {action}"


@tool("open_url", "Відкрити сайт людині в браузері Скайнета (не в її особистому браузері). Щоб прочитати сторінку самому, краще fetch_page.",
      {"url": {"type": "string"}}, ["url"], level=FREE, timeout=30, category="web")
async def open_url(url: str) -> str:
    # Never the person's own browser: it holds their logins, keys and open tabs.
    from . import browser

    p = await browser.goto(url)
    return f"відкрито {p.url}"
