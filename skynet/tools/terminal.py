"""Terminal: run a PowerShell / cmd command (sh elsewhere) with a time limit, the whole process tree killed on stop.

Level by command: plain reading commands run without asking, anything else asks once per session,
deleting / formatting / shutting down / registry or account changes ask every time.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .base import ALWAYS, FREE, SESSION, Context, ToolError, section, tool

section(__name__, "system")

IS_WIN = sys.platform == "win32"

# Read-only commands. Only a single command with no chaining, redirection or sub-expressions counts.
READ_ONLY = re.compile(
    r"^\s*(get-[a-z]+|dir|ls|echo|type|cat|where|where\.exe|which|whoami|hostname|ipconfig|ping|tracert|nslookup|"
    r"systeminfo|tasklist|ver|nvidia-smi|python(\.exe)?\s+(--version|-V)|py\s+(--version|-V)|pip\s+(list|show|--version)|"
    r"node\s+(--version|-v)|npm\s+(--version|-v|ls)|git\s+(status|log|diff|branch|remote|--version)|"
    r"winget\s+(list|search|show)|wmic\s+\w+\s+get|test-path|select-string|measure-object|pwd|date\s*$|time\s*/t)\b",
    re.I)
CHAINING = re.compile(r"[;&<>`]|\|\||\$\(|\n|\r")
PIPE_OK = re.compile(r"^\s*(select-object|select|sort-object|sort|where-object|where|\?|format-(table|list|wide)|ft|fl|"
                     r"measure-object|measure|select-string|out-string|convertto-json|convertto-csv|findstr|more|"
                     r"group-object|first|head|tail|grep|wc)\b", re.I)
DESTRUCTIVE = re.compile(
    r"\b(remove-item|rm|rmdir|rd|del|erase|format(?!-(table|list|wide|custom|hex))(-volume)?|diskpart|clear-disk|initialize-disk|clear-content|"
    r"stop-computer|restart-computer|shutdown|logoff|reg\s+(delete|add)|remove-itemproperty|set-itemproperty|"
    r"net\s+user|net\s+localgroup|new-localuser|remove-localuser|bcdedit|cipher\s+/w|vssadmin|wbadmin|takeown|icacls|"
    r"set-executionpolicy|invoke-webrequest|iwr|curl|wget|start-bitstransfer|invoke-expression|iex|"
    r"uninstall|winget\s+(install|uninstall|upgrade)|choco|pip\s+uninstall|mkfs|dd\s+if=|chmod|chown|sudo|"
    r"stop-process|taskkill|kill|send-mailmessage)\b", re.I)


def command_level(command: str) -> str:
    c = command.strip()
    if DESTRUCTIVE.search(c):
        return ALWAYS
    if not CHAINING.search(c):
        first, *rest = c.split("|")
        if READ_ONLY.match(first) and all(PIPE_OK.match(x) for x in rest):
            return FREE
    return SESSION


def _danger(args: dict[str, Any]) -> str | None:
    return command_level(str(args.get("command", "")))


def _kill_tree(pid: int) -> None:
    try:
        import psutil

        parent = psutil.Process(pid)
        for ch in parent.children(recursive=True):
            try:
                ch.kill()
            except Exception:
                pass
        parent.kill()
    except Exception:
        pass


def _argv(command: str, shell: str) -> list[str]:
    if IS_WIN:
        if shell == "cmd":
            return ["cmd.exe", "/d", "/s", "/c", command]
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + command]
    return ["/bin/sh", "-c", command]


def _decode(b: bytes) -> str:
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace")


@tool("run_command", "Виконати команду в терміналі (PowerShell; shell=cmd для cmd). Для того, чого немає в інших інструментах. "
      "Повертає код виходу і вивід. Небезпечні команди (видалення, вимкнення, реєстр) питають людину.",
      {"command": {"type": "string", "maxLength": 4000},
       "shell": {"type": "string", "enum": ["powershell", "cmd"]},
       "folder": {"type": "string", "description": "робоча тека (необов'язково)"},
       "seconds": {"type": "integer", "minimum": 1, "maximum": 600, "description": "ліміт часу, за замовчуванням 60"}},
      ["command"], level=SESSION, timeout=620, danger=_danger)
async def run_command(command: str, ctx: Context, shell: str = "powershell", folder: str = "", seconds: int = 60) -> str:
    from .files import _expand

    cwd = _expand(folder) if folder else Path.home()
    if not cwd.is_dir():
        raise ToolError(f"немає такої теки: {cwd}")
    flags = 0x08000000 if IS_WIN else 0  # no console window popping up
    try:
        proc = await asyncio.create_subprocess_exec(
            *_argv(command, shell), cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except FileNotFoundError as e:
        raise ToolError(f"не знайшов оболонку: {e}") from None

    async def watch_cancel():
        await ctx.cancel.wait()
        _kill_tree(proc.pid)

    watcher = asyncio.create_task(watch_cancel())
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), seconds)
    except asyncio.TimeoutError:
        _kill_tree(proc.pid)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 3)
        except Exception:
            out = b""
        text = _decode(out or b"").strip()
        return f"зупинив: не завершилась за {seconds} с\n{text[-3000:]}"
    except asyncio.CancelledError:
        _kill_tree(proc.pid)
        raise
    finally:
        watcher.cancel()
    text = _decode(out or b"").strip()
    if len(text) > 6000:
        text = "…(початок обрізано)\n" + text[-6000:]
    code = proc.returncode
    return f"код {code}{' (помилка)' if code else ''}\n{text or '(без виводу)'}"
