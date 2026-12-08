"""Ready system actions that need no AI: brightness, lock, Windows settings pages, saving a screenshot."""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .base import FREE, SESSION, ToolError, tool

IS_WIN = sys.platform == "win32"

SETTINGS = {
    "bluetooth": "bluetooth", "блютуз": "bluetooth", "wifi": "network-wifi", "вайфай": "network-wifi", "wi-fi": "network-wifi",
    "мережа": "network", "інтернет": "network", "звук": "sound", "дисплей": "display", "екран": "display",
    "яскравість": "display", "оновлення": "windowsupdate", "батарея": "batterysaver", "живлення": "powersleep",
    "фон": "personalization-background", "шпалери": "personalization-background", "теми": "themes",
    "миша": "mousetouchpad", "мишка": "mousetouchpad", "мова": "regionlanguage", "клавіатура": "typing",
    "програми": "appsfeatures", "автозапуск": "startupapps", "нічне світло": "nightlight", "сповіщення": "notifications",
    "принтер": "printers", "принтери": "printers", "пам'ять": "storagesense", "диск": "storagesense",
    "конфіденційність": "privacy", "акаунт": "yourinfo", "час": "dateandtime", "дата": "dateandtime",
    "ігровий режим": "gaming-gamemode", "фокус": "quiethours", "не турбувати": "quiethours",
}


@tool("set_brightness", "Поставити яскравість екрана у відсотках (0–100).",
      {"percent": {"type": "integer"}}, ["percent"], level=FREE, timeout=10)
def set_brightness(percent: int) -> str:
    p = max(0, min(100, int(percent)))
    try:
        import screen_brightness_control as sbc  # type: ignore

        sbc.set_brightness(p)  # laptops (WMI) and monitors over DDC/CI
        return f"яскравість {p}%"
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"монітор не дає міняти яскравість ({str(e)[:120]})") from None
    if not IS_WIN:
        raise ToolError("яскравість працює лише на Windows")
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{p})"],
                       capture_output=True, timeout=8, creationflags=0x08000000)
    if r.returncode:
        raise ToolError("цей монітор не дає міняти яскравість з Windows")
    return f"яскравість {p}%"


@tool("lock_pc", "Заблокувати комп'ютер (екран входу).", {}, [], level=SESSION, timeout=5)
def lock_pc() -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    import ctypes

    ctypes.windll.user32.LockWorkStation()  # type: ignore[attr-defined]
    return "заблоковано"


@tool("open_settings", "Відкрити сторінку налаштувань Windows: bluetooth, wifi, звук, дисплей, оновлення, фон, миша, мова, програми, автозапуск, нічне світло…",
      {"page": {"type": "string"}}, ["page"], level=FREE, timeout=5)
def open_settings(page: str) -> str:
    key = page.lower().strip()
    target = SETTINGS.get(key) or key.replace(" ", "")
    uri = f"ms-settings:{target}"
    if IS_WIN:
        import os

        os.startfile(uri)  # type: ignore[attr-defined]
    return f"відкрив налаштування: {page}"


@tool("save_screenshot", "Зберегти скрін екрана в Картинки/Skynet (для людини, не для перегляду моделлю).",
      {}, [], level=FREE, timeout=10)
def save_screenshot() -> str:
    from .screen import grab

    data, *_ = grab(max_w=10000, quality=90)
    d = Path.home() / "Pictures" / "Skynet"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"скрін {datetime.now():%Y-%m-%d %H-%M-%S}.jpg"
    p.write_bytes(data)
    return f"збережено {p}"
