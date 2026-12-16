"""Laptop care and the Stop hotkey.

The local model (llama.cpp) keeps the CPU and the 4 GB GPU at full load. Before each local model call
Skynet checks the battery and the GPU temperature: on battery it moves to the cloud model (or waits for
the charger), and when the GPU is hot it pauses until it cools down. Readings are cached for 20 s, so the
checks cost nothing on fast steps.

The Stop hotkey (Ctrl+Alt+S by default) is a Win32 RegisterHotKey on its own thread: it works while the
model is thinking and while Skynet holds the mouse, without asking the model anything.
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Awaitable, Callable

from .tools import base

IS_WIN = sys.platform == "win32"
_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, fn: Callable[[], Any], ttl: float = 20.0) -> Any:
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        v = fn()
    except Exception:  # noqa: BLE001
        v = None
    _cache[key] = (time.time(), v)
    return v


def battery() -> tuple[int, bool] | None:
    """(percent, on charger) or None on a desktop."""
    def read():
        import psutil

        b = psutil.sensors_battery()
        return (int(b.percent), bool(b.power_plugged)) if b else None
    return _cached("battery", read)


def gpu() -> tuple[int, int] | None:
    """(temperature °C, load %) of the NVIDIA GPU, or None."""
    def read():
        exe = shutil.which("nvidia-smi")
        if not exe:
            return None
        out = subprocess.run([exe, "--query-gpu=temperature.gpu,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=4,
                             creationflags=0x08000000 if IS_WIN else 0).stdout.strip().splitlines()
        if not out:
            return None
        t, u = (int(x.strip()) for x in out[0].split(",")[:2])
        return t, u
    return _cached("gpu", read)


def status() -> str:
    parts = []
    b = battery()
    if b:
        parts.append(f"батарея {b[0]}%" + (" (зарядка)" if b[1] else " (від батареї)"))
    g = gpu()
    if g:
        parts.append(f"GPU {g[0]}°C, навантаження {g[1]}%")
    return ", ".join(parts) or "датчиків не видно"


Emit = Callable[[dict[str, Any]], Awaitable[None]]


async def before_local(cfg: dict[str, Any], emit: Emit) -> str | None:
    """Called before a local model call. Returns a cloud model name to use instead, or None to go on locally.
    May wait (with a note) while the GPU cools down or until the charger is plugged in."""
    b = battery()
    if b and not b[1]:
        mode = cfg.get("local_on_battery", "cloud")
        if mode == "cloud" and (cfg.get("gemini_key") or cfg.get("coarena_key")):
            cloud = cfg.get("cloud_fallback") or "gemini-3.1-flash-lite"
            await emit({"type": "note", "text": f"Ноут від батареї ({b[0]}%): беру хмарну модель {cloud}, щоб не садити батарею"})
            return cloud
        if mode == "pause":
            await emit({"type": "note", "text": "Ноут від батареї: чекаю зарядку (Стоп, щоб перервати)"})
            while True:
                await asyncio.sleep(10)
                _cache.pop("battery", None)
                b = battery()
                if not b or b[1]:
                    break
    hot, cool = int(cfg.get("gpu_temp_pause", 85)), int(cfg.get("gpu_temp_resume", 76))
    g = gpu()
    if g and g[0] >= hot:
        await emit({"type": "note", "text": f"Відеокарта гаряча ({g[0]}°C): даю ноуту охолонути до {cool}°C"})
        end = time.time() + 180
        while time.time() < end:
            await asyncio.sleep(8)
            _cache.pop("gpu", None)
            g = gpu()
            if not g or g[0] <= cool:
                break
    return None


def battery_too_low(cfg: dict[str, Any]) -> bool:
    b = battery()
    return bool(b and not b[1] and b[0] < int(cfg.get("battery_low", 25)))


# ---- Stop hotkey ----------------------------------------------------------------------

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
_hotkey_thread: threading.Thread | None = None


def parse_hotkey(spec: str) -> tuple[int, int]:
    mods, vk = 0x4000, 0  # MOD_NOREPEAT
    for part in spec.lower().replace(" ", "").split("+"):
        if part in MODS:
            mods |= MODS[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit():
            vk = 0x6F + int(part[1:])
        elif part in ("pause", "break"):
            vk = 0x13
        elif part in ("esc", "escape"):
            vk = 0x1B
        else:
            raise ValueError(f"невідома клавіша {part}")
    if not vk:
        raise ValueError("немає основної клавіші")
    return mods, vk


def start_hotkey(spec: str, on_stop: Callable[[], None]) -> bool:
    """Registers the global Stop hotkey on its own thread. on_stop runs on that thread."""
    global _hotkey_thread
    if not IS_WIN or (_hotkey_thread and _hotkey_thread.is_alive()):
        return False
    mods, vk = parse_hotkey(spec)
    ok = threading.Event()

    def run():
        import ctypes
        from ctypes import wintypes

        u = ctypes.windll.user32  # type: ignore[attr-defined]
        if not u.RegisterHotKey(None, 0x5317, mods, vk):
            return
        ok.set()
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                base.STOP.set()
                try:
                    on_stop()
                except Exception:  # noqa: BLE001
                    pass

    _hotkey_thread = threading.Thread(target=run, name="skynet-stop-hotkey", daemon=True)
    _hotkey_thread.start()
    return ok.wait(2)
