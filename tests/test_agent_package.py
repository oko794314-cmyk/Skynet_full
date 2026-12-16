"""Computer-use loop, safety, memory vault, all-day work and laptop care."""
import os
import tempfile

os.environ.setdefault("SKYNET_HOME", tempfile.mkdtemp())

from skynet import agent as agent_mod, config, health, llm, vault  # noqa: E402
from skynet.tools import base, browser, screen, windows  # noqa: E402

from tests.test_core import FakeModel, collect  # noqa: E402


# ---- secrets ------------------------------------------------------------------------

def test_redact_masks_cards_passwords_and_keys_but_not_normal_text():
    out = base.redact("карта 4111 1111 1111 1111, пароль: qwerty123, ключ AIzaSyA1234567890abcdefghij, телефон 0671234567")
    assert "4111 1111" not in out and "****1111" in out
    assert "qwerty123" not in out and "AIzaSy" not in out
    assert "0671234567" in out  # not a card (fails Luhn / too short)
    assert base.redact("pin the window; token count") == "pin the window; token count"


async def test_tool_output_is_redacted_before_the_model_sees_it():
    @base.tool("leak_test", "test", {}, [], category="internal")
    def leak_test() -> str:
        return "password=hunter22"
    out = await base.run(base.REGISTRY["leak_test"], {}, base.Context(cfg={}))
    assert "hunter22" not in out


# ---- risky clicks always ask ------------------------------------------------------------

def test_send_pay_delete_buttons_always_ask():
    screen._state["elements"] = [
        {"name": "Надіслати", "kind": "кнопка", "x": 10, "y": 10, "value": "", "l": 0, "r": 20, "t": 0, "b": 20},
        {"name": "Скасувати", "kind": "кнопка", "x": 50, "y": 10, "value": "", "l": 40, "r": 60, "t": 0, "b": 20},
        {"name": "Pay now", "kind": "кнопка", "x": 90, "y": 10, "value": "", "l": 80, "r": 100, "t": 0, "b": 20}]
    ce = base.REGISTRY["click_element"]
    assert base.level_for(ce, {"n": 1}) == base.ALWAYS
    assert base.level_for(ce, {"name": "скасувати"}) == base.SESSION
    assert base.level_for(ce, {"n": 3}) == base.ALWAYS
    assert base.level_for(base.REGISTRY["click_sequence"], {"names": ["Скасувати", "Надіслати"]}) == base.ALWAYS
    screen._state.update(size=(100, 100), scale=1.0, left=0, top=0, coord="pixels")
    assert base.level_for(base.REGISTRY["click"], {"x": 10, "y": 10}) == base.ALWAYS
    assert base.level_for(base.REGISTRY["click"], {"x": 50, "y": 10}) == base.SESSION
    assert screen.risky("Видалити назавжди") and screen.risky("Оформити замовлення") and not screen.risky("Відкрити")


def test_enter_in_a_messenger_always_asks(monkeypatch):
    monkeypatch.setattr(windows, "fg_title", lambda: "Telegram")
    pk = base.REGISTRY["press_keys"]
    assert base.level_for(pk, {"keys": "enter"}) == base.ALWAYS
    assert base.level_for(pk, {"keys": "ctrl+s"}) == base.SESSION
    assert base.level_for(pk, {"keys": "shift+delete"}) == base.ALWAYS
    assert base.level_for(base.REGISTRY["type_text"], {"text": "hi", "window": "Viber", "enter": True}) == base.ALWAYS
    assert base.level_for(base.REGISTRY["type_text"], {"text": "hi", "window": "Блокнот", "enter": True}) == base.SESSION
    browser._last_url = "https://web.telegram.org/k/"
    assert base.level_for(base.REGISTRY["browser_type"], {"ref": "3", "text": "hi", "submit": True}) == base.ALWAYS
    browser._labels["7"] = "кнопка «Купити квиток»"
    assert base.level_for(base.REGISTRY["browser_click"], {"ref": "7"}) == base.ALWAYS


def test_norm1000_coordinates():
    screen._state.update(size=(1366, 768), scale=1.40556, left=0, top=0, coord="norm1000")
    try:
        assert screen.to_real(500, 500) == (960, 540)
    finally:
        screen._state["coord"] = "pixels"


def test_marks_are_drawn_on_the_screenshot():
    from PIL import Image

    img = Image.new("RGB", (200, 100), "white")
    items = [{"name": "OK", "kind": "кнопка", "l": 10, "r": 60, "t": 30, "b": 60},
             {"name": "напис", "kind": "текст", "l": 0, "r": 5, "t": 0, "b": 5},
             {"name": "Видалити", "kind": "кнопка", "l": 100, "r": 150, "t": 30, "b": 60}]
    marked = screen.draw_marks(img, items, 1.0, 0, 0)
    assert marked == [0, 2]
    assert img.getpixel((10, 45)) != (255, 255, 255)  # the box outline


# ---- Qwen writes tool calls as text ------------------------------------------------------

def test_text_tool_calls_are_parsed():
    clean, calls = llm.parse_text_calls('Клікаю <tool_call>{"name": "click_element", "arguments": {"n": 4}}</tool_call>',
                                        {"click_element"})
    assert clean == "Клікаю" and calls[0]["name"] == "click_element" and calls[0]["args"] == {"n": 4}
    _, calls = llm.parse_text_calls("<tool_call><function=wait><parameter=stable>true</parameter></function></tool_call>")
    assert calls[0]["args"] == {"stable": True}
    _, calls = llm.parse_text_calls('<tool_call>{"name": "rm_rf", "arguments": {}}</tool_call>', {"click"})
    assert calls == []
    assert llm.loose_json('{"x": 1,}') == {"x": 1} and llm.loose_json('{"x": 2') == {"x": 2}


# ---- memory vault --------------------------------------------------------------------------

def test_vault_search_recall_and_journal(tmp_path):
    cfg = dict(config.load(), vault_dir=str(tmp_path / "v"))
    root = vault.root(cfg)
    assert (root / "Головна.md").exists() and (root / "Знання").is_dir()
    (root / "Знання" / "Фільми.md").write_text("# Фільми\n\nЛюбимий кіносайт uaserials.com, серіали дивиться ввечері.\n", "utf-8")
    (root / "Людина" / "Музика.md").write_text("# Музика\n\nСлухає рок.\n", "utf-8")
    hits = vault.search("увімкни серіал на кіносайті", cfg=cfg)
    assert hits and hits[0]["path"] == "Знання/Фільми.md" and "uaserials" in hits[0]["snippet"]
    assert "uaserials" in vault.recall("який мій кіносайт для серіалів", cfg)
    assert vault.recall("погода завтра", cfg) == ""
    vault.log_task("відкрий блокнот, пароль: 12345", "Відкрив", ["open_app", "open_app"], cfg)
    j = vault.recent_journal(cfg)
    assert "відкрий блокнот" in j and "12345" not in j and "open_app" in j


def test_vault_paths_stay_inside(tmp_path):
    cfg = dict(config.load(), vault_dir=str(tmp_path / "v"))
    import pytest

    with pytest.raises(base.ToolError):
        vault.safe_path("../../etc/passwd", cfg)
    assert vault.safe_path("[[Знання/Telegram]]", cfg).name == "Telegram.md"


def test_memory_tools_roundtrip():
    out = vault.memory_write("Знання/Блокнот", "Новий документ: ctrl+n")
    assert "Знання/Блокнот.md" in out
    assert "ctrl+n" in vault.memory_read("Знання/Блокнот")
    assert "Блокнот" in vault.memory_search("як відкрити новий документ у блокноті")
    import pytest

    with pytest.raises(base.ToolError):
        vault.memory_write("Журнал/2026-01-01", "x")


async def test_long_chat_keeps_only_recent_turns_and_writes_journal():
    script = []
    for i in range(10):
        script.append(f"відповідь {i}")
    fm = FakeModel(script)
    a = agent_mod.Agent(lambda cfg: fm)
    a.save_checkpoint = lambda *x, **k: None
    events, emit = collect()
    for i in range(10):
        await a.handle(f"питання номер {i} про котів", emit)
    users = [m for m in a.history if m["role"] == "user"]
    assert len(users) <= int(config.load()["history_turns"])
    assert "питання номер 9" in vault.recent_journal()


# ---- all-day: checkpoint and resume, retries ---------------------------------------------------

async def test_checkpoint_survives_restart():
    fm = FakeModel([("echo_test", {"x": "a"}), ("echo_test", {"x": "b"})])
    a = agent_mod.Agent(lambda cfg: fm)
    events, emit = collect()
    old = config.load()["max_steps"]
    config.save({"max_steps": 2})
    try:
        await a.handle("довга задача", emit)
    finally:
        config.save({"max_steps": old})
    assert any("продовжуй" in e.get("text", "") for e in events if e["type"] == "text")
    b = agent_mod.Agent(lambda cfg: fm)
    assert b.load_checkpoint() == "довга задача"
    assert b.history and b.history[0]["role"] == "user"
    # a finished task leaves nothing to resume
    c = agent_mod.Agent(lambda cfg: FakeModel(["готово"]))
    await c.handle("коротка", emit)
    assert agent_mod.Agent().load_checkpoint() == ""


async def test_dropped_connection_waits_and_retries(monkeypatch):
    slept = []

    async def fast(s):
        slept.append(s)
    monkeypatch.setattr(agent_mod.asyncio, "sleep", fast)
    fm = FakeModel([llm.ModelError("немає зв'язку з local: reset"), "ок"])
    a = agent_mod.Agent(lambda cfg: fm)
    events, emit = collect()
    await a.handle("привіт", emit)
    assert slept == [5] and any(e["type"] == "text" and "ок" in e["text"] for e in events)


async def test_stop_inside_a_tool_ends_the_task():
    @base.tool("stop_test", "test", {}, [], category="internal")
    def stop_test() -> str:
        base.STOP.set()
        raise base.Stopped("зупинено людиною (Стоп)")
    fm = FakeModel([("stop_test", {}), ("echo_test", {"x": "never"})])
    a = agent_mod.Agent(lambda cfg: fm)
    events, emit = collect()
    await a.handle("роби", emit)
    assert any(e["type"] == "stopped" for e in events)
    assert len(fm.script) == 1  # the model was not asked again
    assert a.history[-1]["role"] == "tool"
    base.STOP.clear()


async def test_auto_look_attaches_a_fresh_view(monkeypatch):
    monkeypatch.setattr(screen, "IS_WIN", True)
    monkeypatch.setattr(screen, "settle", lambda *a, **k: None)
    monkeypatch.setattr(screen, "_ui_elements", lambda window="": "Вікно «Блокнот»:\n[1] поле «»")
    monkeypatch.setattr(screen, "observe", lambda marks=True, local=False: {"text": "скрін", "image": b"\xff\xd8jpg"})

    @base.tool("click_fake", "test", {}, [], category="internal")
    def click_fake() -> str:
        return "клікнув"
    monkeypatch.setattr(agent_mod, "ACTIONS", agent_mod.ACTIONS | {"click_fake"})
    a = agent_mod.Agent()
    calls = [{"id": "1", "name": "click_fake", "args": {}}]
    res = [{"id": "1", "name": "click_fake", "output": "клікнув"}]
    events, emit = collect()
    await a._auto_look(calls, res, {"auto_look": "auto"}, True, emit)  # local → text
    assert "Після дії подивився" in res[0]["output"] and "Блокнот" in res[0]["output"] and "image" not in res[0]
    res = [{"id": "1", "name": "click_fake", "output": "клікнув"}]
    await a._auto_look(calls, res, {"auto_look": "auto"}, False, emit)  # cloud → picture
    assert res[0]["image"] == b"\xff\xd8jpg"
    res = [{"id": "1", "name": "click_fake", "output": "клікнув"}]
    await a._auto_look(calls + [{"id": "2", "name": "screenshot", "args": {}}], res + [{"id": "2", "name": "screenshot", "output": "x"}],
                       {"auto_look": "auto"}, False, emit)
    assert "Після дії" not in res[0]["output"]  # the model already looked itself


def test_screen_rules_only_when_needed():
    cfg = config.load()
    assert "Керування ПК" not in agent_mod.system_prompt(cfg)
    assert "Керування ПК" in agent_mod.system_prompt(cfg, {"mouse"})
    assert "mouse" in agent_mod.pick_groups("відкрий блокнот і напиши в ньому привіт", [])


# ---- laptop care ---------------------------------------------------------------------------------

async def test_on_battery_local_moves_to_cloud(monkeypatch):
    monkeypatch.setattr(health, "battery", lambda: (60, False))
    monkeypatch.setattr(health, "gpu", lambda: (60, 90))
    events, emit = collect()
    cfg = dict(config.load(), gemini_key="k", local_on_battery="cloud", cloud_fallback="gemini-x")
    assert await health.before_local(cfg, emit) == "gemini-x"
    cfg["local_on_battery"] = "allow"
    assert await health.before_local(cfg, emit) is None


async def test_hot_gpu_waits_to_cool(monkeypatch):
    temps = iter([(90, 100), (80, 100), (70, 10)])
    monkeypatch.setattr(health, "battery", lambda: None)
    monkeypatch.setattr(health, "gpu", lambda: next(temps))

    async def fast(s):
        pass
    monkeypatch.setattr(health.asyncio, "sleep", fast)
    events, emit = collect()
    assert await health.before_local(dict(config.load()), emit) is None
    assert any("охолонути" in e.get("text", "") for e in events)


def test_hotkey_parse():
    mods, vk = health.parse_hotkey("ctrl+alt+s")
    assert vk == ord("S") and mods & 0x2 and mods & 0x1
    assert health.parse_hotkey("ctrl+shift+f12")[1] == 0x7B


def test_secret_windows_are_blacked_out_even_behind(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(screen, "IS_WIN", True)
    monkeypatch.setattr(windows, "sensitive_rects", lambda: [(".env — Блокнот", (100, 50, 300, 150))])
    img = Image.new("RGB", (400, 200), "white")
    assert screen.mask_secrets(img, 0, 0) == [".env — Блокнот"]
    assert img.getpixel((200, 120)) == (0, 0, 0) and img.getpixel((350, 180)) == (255, 255, 255)

    def broken():
        raise OSError("no windows")
    monkeypatch.setattr(windows, "sensitive_rects", broken)
    img = Image.new("RGB", (40, 20), "white")
    screen.mask_secrets(img, 0, 0)
    assert img.getpixel((30, 10)) == (0, 0, 0)  # fails closed


async def test_failed_last_step_is_shown_even_if_the_model_says_done():
    @base.tool("fail_test", "test", {}, [], category="internal")
    def fail_test() -> str:
        raise base.ToolError("на екрані особисте вікно")
    fm = FakeModel([("fail_test", {}), "Готово, написав!"])
    a = agent_mod.Agent(lambda cfg: fm)
    events, emit = collect()
    await a.handle("напиши в блокноті", emit)
    assert any(e["type"] == "note" and "не вдався" in e["text"] for e in events)


def test_typing_pieces_keep_every_word():
    text = "Космос це таємничий простір, і для нас він є загадкою.\nДругий рядок " * 5
    ps = screen.pieces(text)
    assert "".join(ps) == text and all(len(x) <= 80 for x in ps) and len(ps) > 3
