"""`python -m skynet --doctor` (doctor.bat): checks every tool that is safe to run on this PC, end to end.

Nothing visible changes: file tools work in a scratch folder (Documents/Skynet/_doctor) that is cleaned up,
volume is set to what it already was, a reminder is made and cancelled. Each line: ✅/❌/⏭, time, result.
A copy of the report is saved to %APPDATA%/Skynet/doctor.txt.
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import time
from typing import Any, Awaitable, Callable

from . import agent  # noqa: F401  registers every tool
from . import config
from .tools import base

IS_WIN = sys.platform == "win32"
Check = tuple[str, Callable[[], Awaitable[Any]], Callable[[Any], bool], bool]  # name, run, ok?, windows only


async def call(tool_name: str, ctx: base.Context, **args: Any) -> Any:
    return await base.run(base.REGISTRY[tool_name], args, ctx)


async def expect_error(tool_name: str, ctx: base.Context, **args: Any) -> str:
    try:
        out = await call(tool_name, ctx, **args)
    except base.ToolError as e:
        return f"відмовив: {e}"
    raise AssertionError(f"мав відмовити, а зробив: {str(out)[:120]}")


def build(ctx: base.Context) -> tuple[list[Check], Any]:
    root = config.documents_dir() / "_doctor"
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    r = str(root)
    has = lambda *words: (lambda out: all(w.lower() in str(out).lower() for w in words))  # noqa: E731
    any_ok = lambda out: True  # noqa: E731
    lv = lambda tool, **a: base.level_for(base.REGISTRY[tool], a)  # noqa: E731

    async def volume_same():
        from .tools import pc

        import comtypes  # type: ignore

        comtypes.CoInitialize()
        try:
            cur = round(pc._endpoint().GetMasterVolumeLevelScalar() * 100)
        finally:
            comtypes.CoUninitialize()
        return await call("set_volume", ctx, percent=cur)

    async def clipboard_roundtrip():
        from .tools import sysinfo

        try:
            old = sysinfo._clip_read()
        except base.ToolError:
            old = None
        await call("clipboard", ctx, action="set", text="skynet-doctor-ok")
        got = await call("clipboard", ctx, action="get")
        if old:
            sysinfo._clip_write(old)
        return got

    async def reminder_roundtrip():
        out = await call("set_reminder", ctx, text="перевірка doctor", when="через 3 години")
        rid = out.rsplit("№", 1)[1].rstrip(")")
        listed = await call("list_reminders", ctx)
        gone = await call("cancel_reminder", ctx, what=rid)
        return f"{out} | у списку: {rid in listed} | {gone}"

    async def levels():
        checks = {
            "delete_path": lv("delete_path", path=r) == base.ALWAYS,
            "write_file перезапис": lv("write_file", path=f"{r}/a.txt", text="x") == base.ALWAYS,
            "run_command Remove-Item": lv("run_command", command="Remove-Item x") == base.ALWAYS,
            "run_command Get-Process": lv("run_command", command="Get-Process | Select-Object -First 3") == base.FREE,
            "power": lv("power", action="shutdown") == base.ALWAYS,
            "power cancel": lv("power", action="cancel") == base.FREE,
            "open_path .exe": lv("open_path", path="C:/x/setup.exe") == base.SESSION,
        }
        bad = [k for k, v in checks.items() if not v]
        if bad:
            raise AssertionError("неправильний рівень: " + ", ".join(bad))
        return f"{len(checks)} правил доступу правильні"

    ctx.extra["open_files"] = False
    checks: list[Check] = [
        ("calculate", lambda: call("calculate", ctx, expression="15% від 2400 + 2^10"), has("1 384"), False),
        ("system_info", lambda: call("system_info", ctx), has("пам'ять", "диски"), False),
        ("processes", lambda: call("processes", ctx, sort="cpu", limit=5), any_ok, False),
        ("network_info", lambda: call("network_info", ctx), has("інтернет"), False),
        ("disk_space", lambda: call("disk_space", ctx), has("вільно"), False),
        ("make_folder", lambda: call("make_folder", ctx, path=f"{r}/теки/вкладена"), has("створено"), False),
        ("write_file", lambda: call("write_file", ctx, path=f"{r}/a.txt", text="Привіт, Скайнет!"), has("записано"), False),
        ("write_file append", lambda: call("write_file", ctx, path=f"{r}/a.txt", text="\nдругий рядок", append=True), has("дописано"), False),
        ("read_file", lambda: call("read_file", ctx, path=f"{r}/a.txt"), has("Привіт", "другий"), False),
        ("file_info", lambda: call("file_info", ctx, path=f"{r}/a.txt"), has("розмір"), False),
        ("copy_path", lambda: call("copy_path", ctx, source=f"{r}/a.txt", destination=f"{r}/теки"), has("скопійовано"), False),
        ("copy_path без перезапису", lambda: expect_error("copy_path", ctx, source=f"{r}/a.txt", destination=f"{r}/теки"), has("overwrite"), False),
        ("move_path (перейменувати)", lambda: call("move_path", ctx, source=f"{r}/теки/a.txt", destination="b.txt"), has("b.txt"), False),
        ("find_files", lambda: call("find_files", ctx, query="b.txt", folder=r), has("b.txt"), False),
        ("list_folder", lambda: call("list_folder", ctx, folder=f"{r}/теки"), has("b.txt"), False),
        ("zip_files", lambda: call("zip_files", ctx, paths=[f"{r}/теки"], destination=f"{r}/архів.zip"), has("архів"), False),
        ("unzip_file", lambda: call("unzip_file", ctx, path=f"{r}/архів.zip", destination=f"{r}/розпаковано"), has("розпаковано"), False),
        ("largest_files", lambda: call("largest_files", ctx, folder=r, limit=3), has("найбільші"), False),
        ("make_spreadsheet", lambda: call("make_spreadsheet", ctx, title="_doctor таблиця", headers=["Що", "Сума"], rows=[["Їжа", "3000"], ["Проїзд", "800"]], totals=True), has("таблиця"), False),
        ("make_document", lambda: call("make_document", ctx, title="_doctor документ", text="# Заголовок\n- пункт"), has("документ"), False),
        ("make_presentation", lambda: call("make_presentation", ctx, title="_doctor презентація", slides=[{"title": "Слайд", "bullets": ["раз", "два"]}]), has("презентація"), False),
        ("read_file pptx", lambda: call("read_file", ctx, path=str(config.documents_dir() / "_doctor презентація.pptx")), has("слайд"), False),
        ("edit_spreadsheet", lambda: call("edit_spreadsheet", ctx, path=str(config.documents_dir() / "_doctor таблиця.xlsx"), add_rows=[["Кіно", "400"]], cells={"D1": "Примітка"}), has("+1 рядків"), False),
        ("delete_path (у Кошик)", lambda: call("delete_path", ctx, path=f"{r}/розпаковано"), has("видалено"), False),
        ("захист: не видаляє Документи", lambda: expect_error("delete_path", ctx, path="Документи"), has("відмовив"), False),
        ("захист: не вбиває системне", lambda: expect_error("kill_process", ctx, name="csrss.exe" if IS_WIN else "systemd"), has("відмовив"), False),
        ("захист: close_app «c»", lambda: expect_error("close_app", ctx, name="c"), has("закоротка"), False),
        ("рівні доступу", levels, has("правильні"), False),
        ("run_command", lambda: call("run_command", ctx, command="echo skynet-ok", seconds=20), has("код 0", "skynet-ok"), False),
        ("run_command ліміт часу", lambda: call("run_command", ctx, command="Start-Sleep 5" if IS_WIN else "sleep 5", seconds=1), has("зупинив"), False),
        ("clipboard", clipboard_roundtrip, has("skynet-doctor-ok"), False),
        ("нагадування", reminder_roundtrip, has("у списку: true", "скасовано 1"), False),
        ("fetch_page", lambda: call("fetch_page", ctx, url="https://example.com"), has("example"), False),
        ("web_search", lambda: call("web_search", ctx, query="столиця України"), has("київ"), False),
        ("download_file", lambda: call("download_file", ctx, url="https://www.google.com/robots.txt", folder=r), has("завантажено"), False),
        ("notify", lambda: call("notify", ctx, title="Скайнет", text="Перевірка інструментів: усе гаразд 👌"), has("показано"), True),
        ("list_windows", lambda: call("list_windows", ctx), any_ok, True),
        ("audio_devices", lambda: call("audio_devices", ctx), has("вихід"), True),
        ("set_volume (та сама)", volume_same, has("гучність"), True),
        ("ui_elements", lambda: call("ui_elements", ctx), any_ok, True),
        ("screenshot", lambda: call("screenshot", ctx), lambda out: isinstance(out, dict) and bool(out.get("image")), True),
        ("open_app знаходить Блокнот", lambda: asyncio.to_thread(lambda: __import__("skynet.tools.pc", fromlist=["x"]).find_app("блокнот") or "не знайшов"), lambda out: out != "не знайшов", True),
    ]
    return checks, root


async def run_all() -> tuple[int, int, list[str]]:
    cfg = config.load()
    lines: list[str] = []
    ctx = base.Context(cfg=cfg)
    checks, root = build(ctx)
    ok = total = 0
    for name, fn, good, win_only in checks:
        if win_only and not IS_WIN:
            lines.append(f"⏭  {name}: лише Windows")
            continue
        total += 1
        t0 = time.perf_counter()
        try:
            out = await asyncio.wait_for(fn(), 90)
            passed = bool(good(out))
            shown = out.get("text", "картинка") if isinstance(out, dict) else out
            res = str(shown).replace("\n", " | ")[:140]
        except Exception as e:  # noqa: BLE001
            passed, res = False, f"{type(e).__name__}: {e}"[:200]
        ms = int((time.perf_counter() - t0) * 1000)
        ok += passed
        lines.append(f"{'✅' if passed else '❌'} {name} ({ms} мс): {res}")
    shutil.rmtree(root, ignore_errors=True)
    for f in ("_doctor таблиця.xlsx", "_doctor документ.docx", "_doctor презентація.pptx"):
        try:
            (config.documents_dir() / f).unlink()
        except OSError:
            pass
    return ok, total, lines


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
    ok, total, lines = asyncio.run(run_all())
    report = "\n".join(lines + ["", f"Результат: {ok} з {total} працюють"])
    print(report)
    try:
        (config.home() / "doctor.txt").write_text(report, "utf-8")
    except OSError:
        pass
    return 0 if ok == total else 1
