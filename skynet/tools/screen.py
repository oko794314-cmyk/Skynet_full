"""Seeing the screen and using the mouse and keyboard anywhere.

Cheapest first: `ui_elements` reads the active window's buttons and fields as text
(Windows UI Automation, no picture, a few hundred tokens). `screenshot` sends a
compressed picture only when text is not enough. Clicks take coordinates in the
last screenshot's pixels; Skynet maps them back to the real screen.
"""
from __future__ import annotations

import io
import sys
import time
from typing import Any

from .base import FREE, SESSION, ToolError, tool, section

section(__name__, "screen")

IS_WIN = sys.platform == "win32"
MAX_W = 1366  # wide enough to read text, small enough to be cheap

_state: dict[str, Any] = {"scale": 1.0, "left": 0, "top": 0, "size": (0, 0), "elements": []}


def dpi_aware() -> None:
    """Real pixels everywhere: screenshots and the cursor must use the same coordinates."""
    if IS_WIN:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
            except Exception:
                pass


def grab(max_w: int = MAX_W, quality: int = 60) -> tuple[bytes, tuple[int, int], float, int, int]:
    """JPEG of the primary screen: (bytes, (w, h) of the image, scale to real pixels, left, top)."""
    import mss
    from PIL import Image

    with mss.mss() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    scale = 1.0
    if img.width > max_w:
        scale = img.width / max_w
        img = img.resize((max_w, round(img.height / scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.size, scale, mon["left"], mon["top"]


def to_real(x: float, y: float) -> tuple[int, int]:
    w, h = _state["size"]
    if not w:
        raise ToolError("спершу зроби screenshot, щоб знати координати")
    if not (0 <= x <= w and 0 <= y <= h):
        raise ToolError(f"точка ({x}, {y}) поза скріном {w}x{h}")
    s = _state["scale"]
    return round(_state["left"] + x * s), round(_state["top"] + y * s)


@tool("screenshot", "Подивитись на екран (стиснутий скрін). Дорожче за ui_elements: клич, коли треба побачити картинку, або ui_elements не допоміг. Координати для click беруться з цього скріну.",
      {}, [], heavy=True, timeout=15)
def screenshot() -> dict:
    if not IS_WIN and not _has_display():
        raise ToolError("немає екрана")
    if IS_WIN:
        from .windows import guard_foreground

        guard_foreground()
    data, size, scale, left, top = grab()
    _state.update(scale=scale, size=size, left=left, top=top)
    return {"text": f"скрін {size[0]}x{size[1]} (координати для click у цих пікселях)", "image": data}


def _has_display() -> bool:
    import os

    return bool(os.environ.get("DISPLAY"))


# ---- UI Automation: the window's controls as text ------------------------------

def clean_name(name: str) -> str:
    """Drop icon-font glyphs (private use area): they read as empty boxes to the model."""
    name = "".join(ch for ch in name if not 0xE000 <= ord(ch) <= 0xF8FF)
    return " ".join(name.split())

CLICKABLE = {"ButtonControl", "MenuItemControl", "ListItemControl", "TabItemControl", "HyperlinkControl",
             "CheckBoxControl", "RadioButtonControl", "ComboBoxControl", "TreeItemControl", "EditControl",
             "SplitButtonControl", "DocumentControl"}
KIND_UA = {"ButtonControl": "кнопка", "MenuItemControl": "меню", "ListItemControl": "пункт", "TabItemControl": "вкладка",
           "HyperlinkControl": "посилання", "CheckBoxControl": "галочка", "RadioButtonControl": "перемикач",
           "ComboBoxControl": "список", "TreeItemControl": "пункт", "EditControl": "поле", "SplitButtonControl": "кнопка",
           "DocumentControl": "документ", "TextControl": "текст"}


@tool("ui_elements", "Кнопки, поля, меню і написи активного вікна текстом з номерами (дешево і точно). Далі click_element за номером. Найкраще для програм Windows.",
      {"window": {"type": "string", "description": "яке вікно (необов'язково, інакше активне)"}}, [], timeout=20)
def ui_elements(window: str = "") -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    # The window can close or change while it is being read (a file opening, a dialog): COM then
    # reports «server unavailable». One short retry fixes it; a second failure is told plainly.
    for attempt in range(2):
        try:
            return _ui_elements(window)
        except ToolError:
            raise
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ != "COMError" and "COMError" not in repr(e):
                raise
            if attempt == 0:
                time.sleep(0.7)
    raise ToolError("вікно змінилось, поки я його читав; спробуй ще раз або зроби screenshot")


def _ui_elements(window: str = "") -> str:
    import uiautomation as auto  # type: ignore

    with auto.UIAutomationInitializerInThread():
        if window:
            from .windows import focus, wait_window

            w = wait_window(window, 4)
            if not w:
                raise ToolError(f"не бачу вікна «{window}»")
            focus(w[0])
            root = auto.ControlFromHandle(w[0])
        else:
            from .windows import guard_foreground

            guard_foreground()
            root = auto.GetForegroundControl()
        if root is None:
            raise ToolError("немає активного вікна")
        # Store apps (Settings, Calculator): the frame window only holds the title bar,
        # the content lives in a CoreWindow child.
        if root.ClassName == "ApplicationFrameWindow":
            core = root.Control(searchDepth=1, ClassName="Windows.UI.Core.CoreWindow")
            if core and core.Exists(0, 0):
                root = core
        items: list[dict[str, Any]] = []
        deadline = time.time() + 6
        texts = 0
        for ctrl, depth in auto.WalkControl(root, includeTop=False, maxDepth=40):
            if time.time() > deadline or len(items) >= 150:
                break
            if ctrl.ControlTypeName == "TextControl":
                texts += 1
                if texts > 60:
                    continue
            t = ctrl.ControlTypeName
            if t not in CLICKABLE and t != "TextControl":
                continue
            try:
                r = ctrl.BoundingRectangle
                if r.width() < 3 or r.height() < 3 or ctrl.IsOffscreen:
                    continue
                name = clean_name(ctrl.Name or "")
                if not name and t != "EditControl":
                    continue
                cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                if t == "TextControl" and items and items[-1]["kind"] != "текст":
                    p = items[-1]
                    if name in p["name"] or (p["l"] <= cx <= p["r"] and p["t"] <= cy <= p["b"]):
                        continue  # a button's own caption: already shown with the button
                value = ""
                if t == "EditControl":
                    try:
                        value = ctrl.GetValuePattern().Value[:40]
                    except Exception:
                        value = ""
            except Exception:
                continue
            items.append({"name": name[:60], "kind": KIND_UA.get(t, t), "x": cx, "y": cy, "value": value,
                          "l": r.left, "r": r.right, "t": r.top, "b": r.bottom})
        _state["elements"] = items
        title = root.Name or ""
    if not items:
        return f"Вікно «{title}»: не бачу кнопок через UI Automation (може, гра чи браузер). Зроби screenshot."
    lines = [f"Вікно «{title}»:"]
    for i, it in enumerate(items, 1):
        v = f" = «{it['value']}»" if it["value"] else ""
        lines.append(f"[{i}] {it['kind']} «{it['name']}»{v}")
    return "\n".join(lines)


# ---- Mouse and keyboard -----------------------------------------------------------

def _mouse(x: int, y: int, button: str = "left", double: bool = False) -> None:
    import ctypes

    u = ctypes.windll.user32  # type: ignore[attr-defined]
    u.SetCursorPos(x, y)
    time.sleep(0.05)
    down, up = {"left": (0x02, 0x04), "right": (0x08, 0x10), "middle": (0x20, 0x40)}[button]
    for _ in range(2 if double else 1):
        u.mouse_event(down, 0, 0, 0, 0)
        u.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.06)


def find_element(items: list[dict[str, Any]], n: int = 0, name: str = "") -> int:
    """Index of the element by number, or by its name (exact first, then contains)."""
    if name:
        want = name.lower().strip()
        for pred in (lambda x: x == want, lambda x: x.startswith(want), lambda x: want in x):
            hits = [i for i, it in enumerate(items) if pred(it["name"].lower()) and it["kind"] != "текст"] or \
                   [i for i, it in enumerate(items) if pred(it["name"].lower())]
            if hits:
                return hits[0]
        raise ToolError(f"немає елемента «{name}», зроби ui_elements ще раз")
    if not 1 <= n <= len(items):
        raise ToolError("немає такого номера, зроби ui_elements ще раз")
    return n - 1


@tool("click_element", "Клікнути елемент з ui_elements: за назвою (name, надійніше) або номером (n).",
      {"name": {"type": "string", "description": "назва елемента, напр. «Два», «Умножить на», «OK»"},
       "n": {"type": "integer"}, "button": {"type": "string", "enum": ["left", "right"]}, "double": {"type": "boolean"}},
      [], level=SESSION, timeout=10)
def click_element(n: int = 0, name: str = "", button: str = "left", double: bool = False) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    from .windows import guard_foreground

    guard_foreground()
    if not n and not name:
        raise ToolError("дай name або n")
    items = _state["elements"]
    i = find_element(items, n, name)
    it = items[i]
    _mouse(it["x"], it["y"], button, double)
    time.sleep(0.35)
    return f"клікнув [{i + 1}] {it['kind']} «{it['name']}»"


@tool("click_sequence", "Клікнути кілька елементів з ui_elements підряд за назвами, одним викликом (напр. кнопки калькулятора: [\"Один\", \"Два\", \"Пять\", \"Умножить на\", \"Восемь\", \"Равно\"]).",
      {"names": {"type": "array", "items": {"type": "string"}}}, ["names"], level=SESSION, timeout=40)
def click_sequence(names: list) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    from .windows import guard_foreground

    guard_foreground()
    items = _state["elements"]
    done = []
    for name in names[:40]:
        i = find_element(items, 0, str(name))
        it = items[i]
        _mouse(it["x"], it["y"])
        time.sleep(0.25)
        done.append(it["name"])
    return "клікнув: " + " → ".join(done)


@tool("click", "Клікнути мишкою в точку (x, y) на останньому screenshot. button: left/right/middle, double: подвійний клік.",
      {"x": {"type": "number"}, "y": {"type": "number"}, "button": {"type": "string", "enum": ["left", "right", "middle"]},
       "double": {"type": "boolean"}}, ["x", "y"], level=SESSION, timeout=10)
def click(x: float, y: float, button: str = "left", double: bool = False) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    from .windows import guard_foreground

    guard_foreground()
    rx, ry = to_real(x, y)
    _mouse(rx, ry, button, double)
    time.sleep(0.4)
    return f"клікнув ({int(x)}, {int(y)})"


@tool("drag", "Перетягнути мишкою з (x1, y1) у (x2, y2) на останньому screenshot.",
      {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}},
      ["x1", "y1", "x2", "y2"], level=SESSION, timeout=10)
def drag(x1: float, y1: float, x2: float, y2: float) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    from .windows import guard_foreground

    guard_foreground()
    import ctypes

    u = ctypes.windll.user32  # type: ignore[attr-defined]
    a, b = to_real(x1, y1), to_real(x2, y2)
    u.SetCursorPos(*a)
    u.mouse_event(0x02, 0, 0, 0, 0)
    for i in range(1, 11):
        u.SetCursorPos(int(a[0] + (b[0] - a[0]) * i / 10), int(a[1] + (b[1] - a[1]) * i / 10))
        time.sleep(0.02)
    u.mouse_event(0x04, 0, 0, 0, 0)
    return "перетягнув"


@tool("scroll", "Прокрутити коліщатком: amount > 0 вгору, < 0 вниз (1 = один крок). x, y: де (необов'язково).",
      {"amount": {"type": "integer"}, "x": {"type": "number"}, "y": {"type": "number"}}, ["amount"], level=FREE, timeout=10)
def scroll(amount: int, x: float = -1, y: float = -1) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    import ctypes

    u = ctypes.windll.user32  # type: ignore[attr-defined]
    if x >= 0 and y >= 0:
        u.SetCursorPos(*to_real(x, y))
    u.mouse_event(0x0800, 0, 0, int(amount) * 120, 0)
    return f"прокрутив {amount}"


@tool("type_here", "Надрукувати текст туди, де зараз курсор (після кліку в поле). enter=true натискає Enter.",
      {"text": {"type": "string"}, "enter": {"type": "boolean"}}, ["text"], level=SESSION, timeout=15)
def type_here(text: str, enter: bool = False) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    from .windows import guard_foreground

    guard_foreground()
    from . import windows as w

    old = w._clip_get()
    if not w._clip_set(text.replace("\r\n", "\n").replace("\n", "\r\n")):
        raise ToolError("буфер обміну зайнятий")
    try:
        w._combo(w.VKEYS["ctrl"], ord("V"))
        time.sleep(0.25)
        if enter:
            w._combo(w.VKEYS["enter"])
    finally:
        time.sleep(0.1)
        if old is not None:
            w._clip_set(old)
    return f"надрукував {len(text)} символів"
