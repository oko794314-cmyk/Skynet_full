"""The PC itself: hardware and load, processes, network, power, clipboard, notifications, a safe calculator."""
from __future__ import annotations

import ast
import math
import operator
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any

from .base import ALWAYS, FREE, SESSION, Context, ToolError, section, tool

section(__name__, "system")

IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0

# Killing these crashes or logs out Windows, or kills Skynet itself.
PROTECTED_PROCS = {"system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
                   "services.exe", "lsass.exe", "svchost.exe", "fontdrvhost.exe", "dwm.exe", "explorer.exe",
                   "lsaiso.exe", "memory compression", "secure system", "spoolsv.exe", "audiodg.exe", "conhost.exe",
                   "ctfmon.exe", "sihost.exe", "taskhostw.exe", "msmpeng.exe", "init", "systemd", "kthreadd"}


def _run(args: list[str], timeout: float = 8) -> str:
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return r.stdout.decode(enc)
        except UnicodeDecodeError:
            continue
    return r.stdout.decode("utf-8", errors="replace")


def _human(n: float) -> str:
    from .files import _human as h

    return h(n)


def gpu_info() -> str:
    if not shutil.which("nvidia-smi"):
        return ""
    out = _run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits"])
    lines = []
    for ln in out.strip().splitlines():
        parts = [x.strip() for x in ln.split(",")]
        if len(parts) == 5:
            name, used, total, util, temp = parts
            lines.append(f"Відеокарта: {name}, пам'ять {used}/{total} МБ, навантаження {util}%, {temp}°C")
    return "\n".join(lines)


@tool("system_info", "Стан ПК: процесор, оперативна пам'ять, диски, відеокарта, батарея, скільки працює.",
      {}, [], timeout=15)
def system_info() -> str:
    import psutil

    vm = psutil.virtual_memory()
    lines = [f"Система: {platform.system()} {platform.release()} ({platform.machine()})",
             f"Процесор: {platform.processor() or 'невідомо'}, ядер {psutil.cpu_count()}, "
             f"навантаження {psutil.cpu_percent(interval=0.5):.0f}%",
             f"Оперативна пам'ять: зайнято {_human(vm.used)} з {_human(vm.total)} ({vm.percent:.0f}%)"]
    g = gpu_info()
    if g:
        lines.append(g)
    from .files import disk_space

    lines.append("Диски:\n" + disk_space())
    try:
        b = psutil.sensors_battery()
    except Exception:
        b = None
    if b:
        state = "заряджається" if b.power_plugged else "від батареї"
        lines.append(f"Батарея: {b.percent:.0f}%, {state}")
    up = time.time() - psutil.boot_time()
    lines.append(f"Працює: {int(up // 3600)} год {int(up % 3600 // 60)} хв")
    return "\n".join(lines)


@tool("processes", "Які програми зараз найбільше навантажують ПК (процесор або пам'ять).",
      {"sort": {"type": "string", "enum": ["cpu", "ram"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 40}},
      [], timeout=15)
def processes(sort: str = "ram", limit: int = 10) -> str:
    import psutil

    procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
    if sort == "cpu":
        for p in procs:
            try:
                p.cpu_percent(None)
            except Exception:
                pass
        time.sleep(0.6)
    rows = []
    ncpu = psutil.cpu_count() or 1
    for p in procs:
        try:
            mem = p.info["memory_info"].rss if p.info.get("memory_info") else 0
            cpu = p.cpu_percent(None) / ncpu if sort == "cpu" else 0.0
            rows.append((cpu, mem, p.info.get("name") or "?", p.info["pid"]))
        except Exception:
            continue
    # one line per program: Chrome's 30 processes count as one
    agg: dict[str, list[float]] = {}
    for cpu, mem, name, pid in rows:
        a = agg.setdefault(name, [0.0, 0.0, 0, pid])
        a[0] += cpu
        a[1] += mem
        a[2] += 1
    key = (lambda kv: -kv[1][0]) if sort == "cpu" else (lambda kv: -kv[1][1])
    out = []
    for name, (cpu, mem, n, pid) in sorted(agg.items(), key=key)[:limit]:
        extra = f" ×{int(n)}" if n > 1 else ""
        out.append(f"{name}{extra}: {'%.0f%% CPU, ' % cpu if sort == 'cpu' else ''}{_human(mem)} RAM (pid {pid})")
    return "\n".join(out)


@tool("kill_process", "Примусово завершити програму, яка зависла (за назвою процесу або pid). Системні процеси не чіпає.",
      {"name": {"type": "string", "description": "назва процесу, напр. chrome.exe"}, "pid": {"type": "integer"}},
      [], level=SESSION, timeout=15)
def kill_process(name: str = "", pid: int = 0) -> str:
    import os

    import psutil

    if not name and not pid:
        raise ToolError("скажи назву процесу або pid")
    me = {os.getpid(), os.getppid()}
    targets = []
    if pid:
        try:
            targets = [psutil.Process(pid)]
        except psutil.NoSuchProcess:
            raise ToolError(f"немає процесу {pid}") from None
    else:
        want = name.lower().strip()
        want_exe = want if want.endswith(".exe") else want + ".exe"
        if len(want.removesuffix(".exe")) < 3:
            raise ToolError("назва закоротка, напиши повну назву процесу")
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "").lower()
            if n in (want, want_exe):
                targets.append(p)
        if not targets:
            raise ToolError(f"процес «{name}» не запущено (подивись processes)")
    killed = []
    for p in targets:
        try:
            n = p.name().lower()
        except Exception:
            continue
        if n in PROTECTED_PROCS or p.pid in me or p.pid <= 4:
            raise ToolError(f"{n} — системний процес або сам Скайнет, не завершую")
        try:
            p.kill()
            killed.append(p.pid)
        except psutil.AccessDenied:
            raise ToolError(f"немає прав завершити {n} (потрібен адміністратор)") from None
        except psutil.NoSuchProcess:
            pass
    return f"завершено {len(killed)} процес(ів): {name or pid}"


POWER = {
    "sleep": (["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], "сон"),
    "hibernate": (["shutdown", "/h"], "глибокий сон"),
    "shutdown": (["shutdown", "/s", "/t", "{delay}"], "вимкнення"),
    "restart": (["shutdown", "/r", "/t", "{delay}"], "перезавантаження"),
    "logoff": (["shutdown", "/l"], "вихід із системи"),
    "cancel": (["shutdown", "/a"], "скасування вимкнення"),
}


def _power_danger(args: dict[str, Any]) -> str | None:
    return FREE if args.get("action") == "cancel" else None


@tool("power", "Живлення ПК: sleep (сон), hibernate, shutdown (вимкнути), restart, logoff, cancel (скасувати вимкнення). "
      "delay: через скільки секунд (для shutdown/restart). Завжди питає людину.",
      {"action": {"type": "string", "enum": list(POWER)}, "delay": {"type": "integer", "minimum": 0, "maximum": 86400}},
      ["action"], level=ALWAYS, timeout=15, danger=_power_danger)
def power(action: str, delay: int = 30) -> str:
    if not IS_WIN:
        raise ToolError("працює лише на Windows")
    args, what = POWER[action]
    args = [a.replace("{delay}", str(delay)) for a in args]
    r = subprocess.run(args, capture_output=True, timeout=10, creationflags=NO_WINDOW)
    if r.returncode != 0 and action == "cancel":
        return "вимкнення не було заплановано"
    if r.returncode != 0:
        raise ToolError(f"{what} не вдалось (код {r.returncode})")
    if action in ("shutdown", "restart"):
        return f"{what} через {delay} с (скажи «скасуй вимкнення», щоб зупинити)"
    return f"{what}: виконано"


def _internet(host: str = "1.1.1.1", port: int = 443, timeout: float = 3) -> float | None:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return (time.perf_counter() - t0) * 1000
    except OSError:
        return None


def _local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "невідомо"


@tool("network_info", "Мережа: чи є інтернет, швидкість відгуку, локальна IP, назва Wi-Fi.", {}, [], timeout=15)
def network_info() -> str:
    ms = _internet()
    lines = [f"Інтернет: {'є, відгук %.0f мс' % ms if ms is not None else 'немає'}", f"Локальна IP: {_local_ip()}"]
    if ms is not None:
        dns = _internet("google.com", 443)
        if dns is None:
            lines.append("Увага: IP доступні, але назви сайтів не відкриваються (проблема з DNS)")
    if IS_WIN:
        out = _run(["netsh", "wlan", "show", "interfaces"])
        m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
        sig = re.search(r"^\s*(?:Signal|Сигнал)\s*:\s*(\d+)%", out, re.M)
        if m:
            lines.append(f"Wi-Fi: {m.group(1).strip()}" + (f", сигнал {sig.group(1)}%" if sig else ""))
        else:
            lines.append("Wi-Fi: не підключено (можливо, кабель)")
    return "\n".join(lines)


# ---- clipboard ----------------------------------------------------------------

def _clip_read() -> str | None:
    if IS_WIN:
        from .windows import _clip_get

        return _clip_get()
    for cmd in (["wl-paste", "-n"], ["xclip", "-selection", "clipboard", "-o"], ["pbpaste"]):
        if shutil.which(cmd[0]):
            return _run(cmd, 3)
    raise ToolError("буфер обміну недоступний")


def _clip_write(text: str) -> bool:
    if IS_WIN:
        from .windows import _clip_set

        return _clip_set(text)
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
        if shutil.which(cmd[0]):
            r = subprocess.run(cmd, input=text.encode(), timeout=3)
            return r.returncode == 0
    raise ToolError("буфер обміну недоступний")


@tool("clipboard", "Буфер обміну: action=get прочитати скопійоване, action=set покласти текст (щоб людина вставила Ctrl+V).",
      {"action": {"type": "string", "enum": ["get", "set"]}, "text": {"type": "string"}}, ["action"], timeout=8)
def clipboard(action: str, text: str = "") -> str:
    if action == "get":
        got = _clip_read()
        if not got:
            return "буфер порожній (або там не текст)"
        from .windows import is_sensitive

        if is_sensitive(got[:200]) and re.search(r"(sk-|AIza|pplx-|ghp_)[\w-]{10,}", got):
            return "у буфері схоже на ключ чи пароль: не читаю"
        return got[:4000] + ("…(обрізано)" if len(got) > 4000 else "")
    if not text:
        raise ToolError("порожній текст")
    if not _clip_write(text):
        raise ToolError("буфер зайнятий іншою програмою, спробуй ще раз")
    return f"у буфері {len(text)} символів, можна вставити Ctrl+V"


# ---- notifications ------------------------------------------------------------

def toast(title: str, text: str) -> bool:
    """A Windows notification in the corner. No extra packages: the WinRT API through PowerShell."""
    if not IS_WIN:
        return False
    esc = lambda s: (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
                     .replace('"', "&quot;").replace("'", "''"))
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast scenario=\"reminder\"><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(text)}</text></binding></visual>"
          "<audio src=\"ms-winsoundevent:Notification.Reminder\"/><actions><action content=\"OK\" arguments=\"ok\" activationType=\"system\"/></actions></toast>');"
          "$t = New-Object Windows.UI.Notifications.ToastNotification $x;"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=10, creationflags=NO_WINDOW)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@tool("notify", "Показати сповіщення в кутку екрана Windows (і в Лабі).",
      {"title": {"type": "string", "maxLength": 100}, "text": {"type": "string", "maxLength": 500}}, ["text"],
      timeout=12, category="time")
async def notify(text: str, ctx: Context, title: str = "Скайнет") -> str:
    import asyncio

    if ctx.emit:
        await ctx.emit({"type": "notify", "title": title, "text": text})
    shown = await asyncio.to_thread(toast, title, text)
    return "сповіщення показано" if shown or ctx.emit else "сповіщення не показалось"


# ---- calculator ---------------------------------------------------------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": round, "sin": math.sin, "cos": math.cos, "tan": math.tan,
          "log": math.log, "log10": math.log10, "ln": math.log, "exp": math.exp, "floor": math.floor,
          "ceil": math.ceil, "min": min, "max": max, "pi": math.pi, "e": math.e}


def safe_eval(expr: str) -> float:
    s = expr.strip().lower().replace("×", "*").replace("·", "*").replace("÷", "/").replace("^", "**").replace("−", "-")
    if not re.search(r"[a-z]\s*\(", s):  # 2,5 → 2.5, but max(1,2) keeps its comma
        s = re.sub(r"(\d),(\d)", r"\1.\2", s)
    s = re.sub(r"(\d)\s+(?=\d{3}\b)", r"\1", s)       # 10 000 → 10000
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*(?:від|of)\s*", r"\1/100*", s)  # 15% від 200
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", s)
    if len(s) > 300:
        raise ToolError("задовгий вираз")
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError:
        raise ToolError(f"не розумію вираз «{expr}»") from None

    def ev(n: ast.AST) -> Any:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 1000 or abs(a) > 1e6):
                raise ToolError("завелике число")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Name) and n.id in _FUNCS and not callable(_FUNCS[n.id]):
            return _FUNCS[n.id]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ToolError(f"у виразі є щось, крім чисел і математики: «{expr}»")

    try:
        return ev(tree)
    except ZeroDivisionError:
        raise ToolError("ділення на нуль") from None
    except (ValueError, OverflowError, TypeError) as e:
        raise ToolError(f"не можна порахувати: {e}") from None


def fmt_num(v: float) -> str:
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        v = int(v)
    if isinstance(v, int):
        return f"{v:,}".replace(",", " ")
    return f"{v:,.6g}".replace(",", " ") if abs(v) >= 1e6 else f"{round(v, 6):g}"


@tool("calculate", "Точно порахувати вираз: 15% від 2400, (1200+350)*12, sqrt(2), 2^10. Краще, ніж рахувати самому.",
      {"expression": {"type": "string", "maxLength": 300}}, ["expression"], timeout=3, category="memory")
def calculate(expression: str) -> str:
    return f"{expression.strip()} = {fmt_num(safe_eval(expression))}"
