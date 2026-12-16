import asyncio
import json
import os
import tempfile

import pytest

os.environ["SKYNET_HOME"] = tempfile.mkdtemp()

from skynet import agent as agent_mod, config, llm, protocols  # noqa: E402
from skynet.tools import base, media, office, pc  # noqa: E402


# ---- a fake model that replays a script -------------------------------------

class FakeModel:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def stream(self, model, thinking, system, history, tools):
        self.calls.append((model, thinking, len(history)))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        turn = llm.Turn(model=model)
        if isinstance(step, str):
            for w in step.split(" "):
                turn.text += w + " "
                yield {"type": "text", "text": w + " "}
        else:
            turn.calls = [{"id": "c1", "name": step[0], "args": step[1]}]
        yield {"type": "done", "turn": turn}


def collect():
    events = []

    async def emit(ev):
        events.append(ev)
    return events, emit


@base.tool("echo_test", "test", {"x": {"type": "string"}}, ["x"])
def echo_test(x: str) -> str:
    return "echo " + x


@base.tool("heavy_test", "test", {}, [], heavy=True)
def heavy_test() -> str:
    return "ok"


@base.tool("session_test", "test", {}, [], level=base.SESSION)
def session_test() -> str:
    return "changed"


@base.tool("slow_test", "test", {}, [], timeout=0.2)
async def slow_test() -> str:
    await asyncio.sleep(5)
    return "never"


async def test_hi_is_one_model_call_with_minimal_thinking():
    fm = FakeModel(["Привіт! Чим допомогти?"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("привіт", emit)
    assert fm.calls == [(config.DEFAULTS["chat_model"], "minimal", 1)]
    assert "".join(e["text"] for e in ev if e["type"] == "text").strip() == "Привіт! Чим допомогти?"
    assert ev[-1]["type"] == "end"


async def test_tool_loop_and_switch_to_task_model_after_heavy_tool():
    fm = FakeModel([("heavy_test", {}), ("echo_test", {"x": "a"}), "Готово"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("зроби щось велике", emit)
    models = [c[0] for c in fm.calls]
    assert models == [config.DEFAULTS["chat_model"], config.DEFAULTS["task_model"], config.DEFAULTS["task_model"]]
    done = [e for e in ev if e["type"] == "step_done"]
    assert [d["ok"] for d in done] == [True, True]
    assert done[1]["result"] == "echo a"


async def test_bad_args_and_unknown_tool_are_reported_not_crashing():
    fm = FakeModel([("echo_test", {}), ("nope", {}), "ок"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("тест", emit)
    done = [e for e in ev if e["type"] == "step_done"]
    assert not done[0]["ok"] and "не вистачає" in done[0]["result"]
    assert not done[1]["ok"]


async def test_tool_timeout():
    fm = FakeModel([("slow_test", {}), "ок"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("тест", emit)
    done = [e for e in ev if e["type"] == "step_done"][0]
    assert not done["ok"] and "не встиг" in done["result"]


async def test_session_permission_asks_once():
    fm = FakeModel([("session_test", {}), ("session_test", {}), "ок"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev = []

    async def emit(e):
        ev.append(e)
        if e["type"] == "approve":
            a.answer(e["id"], "session")
    await a.handle("тест", emit)
    assert len([e for e in ev if e["type"] == "approve"]) == 1
    assert all(e["ok"] for e in ev if e["type"] == "step_done")


async def test_denied_permission():
    fm = FakeModel([("session_test", {}), "добре"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev = []

    async def emit(e):
        ev.append(e)
        if e["type"] == "approve":
            a.answer(e["id"], "no")
    await a.handle("тест", emit)
    d = [e for e in ev if e["type"] == "step_done"][0]
    assert not d["ok"] and "не дозволила" in d["result"]


async def test_stop_mid_tool_keeps_history_valid():
    fm = FakeModel([("slow_test", {}), "ок", "наступна відповідь"])
    base.REGISTRY["slow_test"].timeout = 10
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    t = asyncio.create_task(a.handle("тест", emit))
    await asyncio.sleep(0.2)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    base.REGISTRY["slow_test"].timeout = 0.2
    assert any(e["type"] == "stopped" for e in ev)
    # history ends with a function response, so the next request is valid
    assert a.history[-1]["role"] == "tool" and a.history[-1]["results"][0]["output"] == "скасовано людиною"


async def test_overloaded_chat_model_falls_back_to_task_model():
    fm = FakeModel([llm.ModelError("overloaded 503"), "Привіт"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("привіт", emit)
    assert [c[0] for c in fm.calls] == [config.DEFAULTS["chat_model"], config.DEFAULTS["task_model"]]


async def test_protocol_runs_without_model():
    fm = FakeModel([])
    a = agent_mod.Agent(lambda cfg: fm)
    protocols.save_all([{"name": "Тест", "phrases": ["тестовий режим"], "say": "Готово.",
                         "steps": [{"tool": "echo_test", "args": {"x": "1"}}, {"tool": "echo_test", "args": {"x": "2"}}]}])
    ev, emit = collect()
    await a.handle("Скайнет, тестовий режим!", emit)
    assert fm.calls == []
    assert [e["result"] for e in ev if e["type"] == "step_done"] == ["echo 1", "echo 2"]
    protocols._path().unlink()


def test_protocol_matching():
    items = protocols.DEFAULT_PROTOCOLS
    assert protocols.match("режим навчання", items)["name"] == "Навчання"
    assert protocols.match("Скайнет, ігровий режим", items)["name"] == "Гра"
    assert protocols.match("розкажи про режим навчання", items) is None


def test_quick_commands():
    assert protocols.quick("гучність 30") == [("set_volume", {"percent": 30})]
    assert protocols.quick("Скайнет, постав гучність на 45%") == [("set_volume", {"percent": 45})]
    assert protocols.quick("пауза") == [("media_key", {"action": "play_pause"})]
    assert protocols.quick("увімкни фільм дюна") is None


def test_find_app():
    idx = {"telegram": "t.lnk", "telegram desktop uninstall": "u.lnk", "google chrome": "c.lnk",
           "visual studio code": "v.lnk", "steam": "s.lnk"}
    assert pc.find_app("телеграм", idx)[0] == "telegram"
    assert pc.find_app("Chrome", idx)[0] == "google chrome"
    assert pc.find_app("вс код", idx)[0] == "visual studio code"
    assert pc.find_app("стім", idx)[0] == "steam"
    assert pc.find_app("фотошоп", idx) is None


def test_film_link_pick():
    links = [
        {"href": "https://uaserials.com/genre/fantasy/", "text": "Фантастика", "img": False, "path": "/genre/fantasy/"},
        {"href": "https://uaserials.com/1234-dyuna.html", "text": "Дюна / Dune (2021)", "img": True, "path": "/1234-dyuna.html"},
        {"href": "https://uaserials.com/999-dyuna-2.html", "text": "Дюна: Частина друга", "img": True, "path": "/999-dyuna-2.html"},
    ]
    assert media.pick("Дюна", links)["href"].endswith("1234-dyuna.html")
    assert media.pick("Дюна частина друга", links)["href"].endswith("999-dyuna-2.html")
    assert media.pick("Аватар", links) is None


def test_office_files(tmp_path):
    p = office.build_presentation("Космос", [{"title": "Сонце", "bullets": ["зірка", "8 хвилин світла"]}],
                                  tmp_path / "a.pptx", "тест")
    from pptx import Presentation

    assert len(Presentation(str(p)).slides) == 2
    x = office.build_spreadsheet("Витрати", ["Що", "Сума"], [["їжа", "1200"], ["транспорт", "300,5"]],
                                 tmp_path / "b.xlsx", totals=True)
    import openpyxl

    ws = openpyxl.load_workbook(str(x)).active
    assert ws["B2"].value == 1200 and ws["B4"].value == "=SUM(B2:B3)"
    d = office.build_document("Звіт", "# Розділ\n- пункт\nтекст", tmp_path / "c.docx")
    assert d.exists()


def test_all_tool_schemas_are_valid_for_gemini():
    from google.genai import types

    for t in base.REGISTRY.values():
        s = t.schema()
        types.FunctionDeclaration(name=s["name"], description=s["description"], parameters_json_schema=s["parameters"])
        assert len(t.description) < 300


def test_system_prompt_is_small():
    p = agent_mod.system_prompt(config.load())
    assert len(p) < 2500


def test_server_rejects_foreign_origin():
    from skynet import server

    assert server.origin_ok(None)
    assert server.origin_ok("http://127.0.0.1:8777")
    assert not server.origin_ok("https://evil.example")
    assert not server.origin_ok("http://127.0.0.1.evil.com")


def test_quick_many_apps_and_minimize(monkeypatch):
    idx = {"калькулятор": "c", "google chrome": "g", "блокнот": "n", "telegram": "t"}
    monkeypatch.setattr(pc, "app_index", lambda refresh=False: idx)
    assert protocols.quick("запусти калькулятор, хром і блокнот") == [
        ("open_app", {"name": "калькулятор"}), ("open_app", {"name": "хром"}), ("open_app", {"name": "блокнот"})]
    # a task with typing is not a plain command: it goes to the model
    assert protocols.quick("запусти блокнот і напиши в ньому привіт") is None
    assert protocols.quick("згорни всі вкладки") == [("window", {"action": "minimize_all"})]
    assert protocols.quick("Скайнет, покажи робочий стіл") == [("window", {"action": "minimize_all"})]


def test_window_matching():
    from skynet.tools import windows

    wins = [(1, "Скайнет Лаб", "msedge.exe"), (2, "Без імені - Блокнот", "Notepad.exe"), (3, "Калькулятор", "CalculatorApp.exe"),
            (4, "Нова вкладка - Google Chrome", "chrome.exe")]
    assert windows.match_window("блокнот", wins)[0] == 2
    assert windows.match_window("notepad", wins)[0] == 2
    assert windows.match_window("калькулятор", wins)[0] == 3
    assert windows.match_window("хром", wins)[0] == 4
    assert windows.match_window("телеграм", wins) is None


def test_window_prefers_fresh_document_and_skips_junk():
    from skynet.tools import windows

    wins = [(1, ".env — Блокнот", "Notepad.exe"), (2, "Без имени — Блокнот", "Notepad.exe")]
    assert windows.match_window("блокнот", wins)[0] == 2
    assert windows.is_junk("Интерфейс ввода Windows", "TextInputHost.exe")
    assert windows.is_junk("NVIDIA GeForce Overlay", "NVIDIA Overlay.exe")
    assert not windows.is_junk("Калькулятор", "ApplicationFrameHost.exe")


def test_history_converts_for_both_providers():
    hist = [{"role": "user", "text": "відкрий блокнот"},
            {"role": "assistant", "text": "", "calls": [{"id": "call_1", "name": "open_app", "args": {"name": "блокнот"}}],
             "raw": None, "provider": "coarena"},
            {"role": "tool", "results": [{"id": "call_1", "name": "open_app", "output": "відкрито: блокнот"}]},
            {"role": "assistant", "text": "Готово", "calls": [], "raw": None, "provider": "coarena"}]
    g = llm.to_gemini(hist)
    assert [c.role for c in g] == ["user", "model", "user", "model"]
    assert g[1].parts[0].function_call.name == "open_app"
    assert g[1].parts[0].thought_signature == b"skip_thought_signature_validator"
    o = llm.to_openai("sys", hist)
    assert [m["role"] for m in o] == ["system", "user", "assistant", "tool", "assistant"]
    assert o[2]["tool_calls"][0]["function"]["name"] == "open_app" and o[3]["tool_call_id"] == "call_1"
    assert llm.split_model("coarena/claude-haiku-5-5") == ("coarena", "claude-haiku-5-5")
    assert llm.split_model("gemini-flash-latest") == ("gemini", "gemini-flash-latest")


async def test_openai_compat_streams_text_and_tool_calls(monkeypatch):
    import httpx

    sse = "\n".join([
        'data: {"choices":[{"delta":{"content":"Від"}}]}',
        'data: {"choices":[{"delta":{"content":"криваю"}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"t1","function":{"name":"open_app","arguments":"{\\"na"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"me\\":\\"chrome\\"}"}}]}}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5}}',
        "data: [DONE]", ""])
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    m = llm.OpenAICompat("coarena", "k123", "https://coarena.ai/api/v1")
    evs = [e async for e in m.stream("claude-haiku-5-5", "minimal", "sys", [{"role": "user", "text": "хром"}],
                                     [base.REGISTRY["open_app"].schema()])]
    turn = evs[-1]["turn"]
    assert turn.text == "Відкриваю" and turn.calls == [{"id": "t1", "name": "open_app", "args": {"name": "chrome"}}]
    assert seen["auth"] == "Bearer k123" and b'"tools"' in seen["body"]
    assert turn.usage["in"] == 10


def test_quick_system_commands():
    assert protocols.quick("яскравість 70") == [("set_brightness", {"percent": 70})]
    assert protocols.quick("заблокуй комп") == [("lock_pc", {})]
    assert protocols.quick("зроби скрін") == [("save_screenshot", {})]
    assert protocols.quick("відкрий налаштування bluetooth") == [("open_settings", {"page": "bluetooth"})]


async def test_screenshot_goes_to_model_once(monkeypatch):
    @base.tool("shot_test", "test", {}, [])
    def shot_test():
        return {"text": "скрін 10x10", "image": b"\xff\xd8jpeg"}

    fm = FakeModel([("shot_test", {}), ("shot_test", {}), "бачу"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("що на екрані", emit)
    tools = [m for m in a.history if m["role"] == "tool"]
    assert "image" not in tools[0]["results"][0] and "прибрано" in tools[0]["results"][0]["output"]
    assert tools[1]["results"][0]["image"] == b"\xff\xd8jpeg"
    assert any("image" in e for e in ev if e["type"] == "step_done")
    g = llm.to_gemini(a.history)
    assert g[-2].parts[-1].inline_data.mime_type == "image/jpeg"
    o = llm.to_openai("s", a.history)
    assert o[-2]["role"] == "user" and o[-2]["content"][1]["type"] == "image_url"


def test_click_needs_a_screenshot_first():
    from skynet.tools import screen

    screen._state["size"] = (0, 0)
    with pytest.raises(base.ToolError):
        screen.to_real(10, 10)
    screen._state.update(size=(1366, 768), scale=1.40556, left=0, top=0)
    assert screen.to_real(683, 384) == (960, 540)


async def test_loop_guard_stops_third_identical_click():
    fm = FakeModel([("echo_test", {"x": "a"}), ("echo_test", {"x": "a"}), ("echo_test", {"x": "a"}), "не вийшло"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("тест", emit)
    assert len([e for e in ev if e["type"] == "step_done"]) == 2
    assert agent_mod.call_signature("click", {"x": 100, "y": 200}) == agent_mod.call_signature("click", {"x": 104, "y": 196})


async def test_missing_model_falls_back_to_other():
    fm = FakeModel([llm.ModelError("немає моделі x"), "Привіт"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("привіт", emit)
    assert len(fm.calls) == 2 and fm.calls[0][0] != fm.calls[1][0]


def test_thought_leak_filter():
    assert llm.clean_start("thought thought", "") == ""
    assert llm.clean_start("Sadathought45,11 грн", "") == "45,11 грн"
    assert llm.clean_start("romb", "", signed=True) == ""
    assert llm.clean_start('Badge{"number": 1}', "", signed=True) == ""
    assert llm.clean_start("Привіт", "") == "Привіт"
    assert llm.clean_start("thought", "Я подумав") == "thought"


def test_ui_element_names_and_lookup():
    from skynet.tools import screen

    assert screen.clean_name("") == "" and screen.clean_name(" Два \n") == "Два"
    items = [{"name": "Калькулятор", "kind": "текст"}, {"name": "Два", "kind": "кнопка"},
             {"name": "Двадцять", "kind": "кнопка"}, {"name": "Умножить на", "kind": "кнопка"}]
    assert screen.find_element(items, name="два") == 1
    assert screen.find_element(items, name="умножить") == 3
    assert screen.find_element(items, n=3) == 2
    with pytest.raises(base.ToolError):
        screen.find_element(items, name="сім")


def test_list_folder_and_empty_find(tmp_path):
    from skynet.tools import files

    (tmp_path / "a").mkdir()
    (tmp_path / "b.txt").write_text("x")
    out = files.list_folder(str(tmp_path))
    assert "тек 1, файлів 1" in out and "a" in out and "b.txt" in out
    with pytest.raises(base.ToolError):
        files.find_files("*")


async def test_old_tool_outputs_are_shortened():
    fm = FakeModel([("echo_test", {"x": "y" * 1000}), "ok", "ok2"])
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("перше", emit)
    await a.handle("друге", emit)
    out = [m for m in a.history if m["role"] == "tool"][0]["results"][0]["output"]
    assert len(out) < 400 and out.endswith("(скорочено)")


def test_tool_groups_keep_requests_small():
    import json

    core = agent_mod.tool_schemas(set())
    names = {t["name"] for t in core}
    assert "open_app" in names and "more_tools" in names and "browser_open" not in names and "make_presentation" not in names
    assert len(json.dumps(core, ensure_ascii=False)) < 9000
    assert "office" in agent_mod.pick_groups("зроби презентацію про космос", [])
    hist = [{"role": "assistant", "calls": [{"name": "screenshot", "args": {}}]}]
    assert "mouse" in agent_mod.pick_groups("далі", hist)


async def test_more_tools_adds_group_mid_request():
    fm = FakeModel([("more_tools", {"group": "office"}), "ok"])
    seen = []
    orig = fm.stream

    async def spy(model, thinking, system, history, tools):
        seen.append({t["name"] for t in tools})
        async for e in orig(model, thinking, system, history, tools):
            yield e
    fm.stream = spy
    a = agent_mod.Agent(lambda cfg: fm)
    ev, emit = collect()
    await a.handle("привіт", emit)
    assert "make_presentation" not in seen[0] and "make_presentation" in seen[1]


def test_flat_spreadsheet_rows_are_fixed():
    assert office.fix_rows(["Що", "Сума"], ["Їжа", "3000", "Проїзд", "800"]) == [["Їжа", "3000"], ["Проїзд", "800"]]
    assert office.fix_rows(["Що", "Сума"], [["Їжа", "3000"]]) == [["Їжа", "3000"]]


def test_sensitive_windows():
    from skynet.tools import windows

    for t in ("API keys · Coarena — Google Chrome", ".env — Блокнот", "Приват24", "Bitwarden", "Менеджер паролів"):
        assert windows.is_sensitive(t), t
    for t in ("Калькулятор", "Без имени — Блокнот", "YouTube — Google Chrome", "Скайнет Лаб"):
        assert not windows.is_sensitive(t), t


async def test_web_search_falls_back_to_duckduckgo(monkeypatch):
    import httpx
    from skynet.tools import web

    page = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fminfin.com.ua%2F&rut=x">Курс долара</a>'
            '<a class="result__snippet" href="x">Долар 41,50 грн</a>')
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)), **kw))
    ctx = base.Context(cfg={"perplexity_key": "", "gemini_key": ""})
    out = await web.web_search("курс долара", ctx)
    assert "41,50" in out and "minfin.com.ua" in out


async def test_local_qwen_provider_thinking_off_and_autostart(monkeypatch):
    import httpx

    assert llm.split_model("local/qwen4-35b") == ("local", "qwen4-35b")
    sse = 'data: {"choices":[{"delta":{"content":"Привіт"}}]}\ndata: [DONE]\n'
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.read())
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    state = {"up": False, "started": 0}

    async def fake_up(base, timeout=3):
        return state["up"]

    async def fake_start(base, script, wait=180):
        state["started"] += 1
        state["up"] = True
        return True

    monkeypatch.setattr(llm, "local_up", fake_up)
    monkeypatch.setattr(llm, "start_local", fake_start)
    m = llm.Router({"local_key": "", "local_base": "http://127.0.0.1:8080/v1", "local_start": "x.bat",
                    "local_timeout": 300})._for("local")
    evs = [e async for e in m.stream("qwen4-35b", "minimal", "sys", [{"role": "user", "text": "привіт"}], [])]
    assert evs[0]["type"] == "retry" and state["started"] == 1
    assert evs[-1]["turn"].text == "Привіт" and evs[-1]["turn"].model == "local/qwen4-35b"
    assert seen["auth"] is None and seen["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    evs = [e async for e in m.stream("qwen4-35b", "high", "sys", [{"role": "user", "text": "складне"}], [])]
    assert state["started"] == 1 and seen["body"]["chat_template_kwargs"] == {"enable_thinking": True}


def test_local_key_is_read_from_file(tmp_path, monkeypatch):
    from skynet import config

    f = tmp_path / "key.txt"
    f.write_text("# llama-server key\nsecret123\n", "utf-8")
    monkeypatch.setenv("SKYNET_HOME", str(tmp_path))
    config.save({"local_key_file": str(f)})
    cfg = config.load()
    assert cfg["local_key"] == "secret123" and config.public(cfg)["local_key"] == "…t123"


def _long_history(turns: int = 40) -> list:
    h = []
    for i in range(turns):
        h.append({"role": "user", "text": f"Задача {i}: " + "деталі " * 60})
        h.append({"role": "assistant", "text": "", "calls": [{"id": f"c{i}", "name": "open_app", "args": {"name": f"app{i}"}}]})
        h.append({"role": "tool", "results": [{"id": f"c{i}", "name": "open_app", "output": "відкрито " + "x" * 400}]})
        h.append({"role": "assistant", "text": f"Готово {i}. " + "пояснення " * 40, "calls": []})
    return h


def _pairs_intact(h: list) -> bool:
    for i, m in enumerate(h):
        if m["role"] == "tool":
            prev = h[i - 1] if i else None
            if not prev or prev["role"] != "assistant" or {c["id"] for c in prev["calls"]} != {r["id"] for r in m["results"]}:
                return False
    return True


async def test_compaction_keeps_long_chat_under_limit_and_tool_pairs_whole():
    class FakeApi:
        def __init__(self):
            self.prompts = []

        async def stream(self, model, thinking, system, history, tools):
            self.prompts.append(history[0]["text"])
            yield {"type": "done", "turn": llm.Turn(text="Людина відкривала програми app0…app35, все вдалося.")}

    h = _long_history()
    system, tools = "sys " * 200, [base.REGISTRY["open_app"].schema()]
    limit = int(llm.LOCAL_CTX * llm.COMPACT_SHARE)
    assert llm.estimate_tokens(system, h, tools) > limit
    api = FakeApi()
    new = await llm.compact_history(api, "qwen4-35b", system, h, tools, limit)
    assert new is not None and llm.estimate_tokens(system, new, tools) <= limit
    assert "Короткий зміст" in new[0]["text"] and "app35" in new[0]["text"]
    assert _pairs_intact(new) and new[-1] == h[-1]
    assert "Задача 0" in api.prompts[0]  # the oldest turns went into the summary
    # a short chat is left alone
    assert await llm.compact_history(api, "qwen4-35b", system, h[-4:], tools, limit) is None


async def test_compaction_keeps_the_task_when_one_task_has_many_steps():
    h = [{"role": "user", "text": "Знайди всі звіти й зведи їх у таблицю"}]
    for i in range(60):
        h.append({"role": "assistant", "text": "", "calls": [{"id": f"s{i}", "name": "open_app", "args": {"name": f"f{i}"}}]})
        h.append({"role": "tool", "results": [{"id": f"s{i}", "name": "open_app", "output": "y" * 900}]})
    plan = llm.plan_compaction("sys", h, [], 4000)
    assert plan is not None
    old, task, recent = plan
    assert task == [h[0]] and recent[-1] == h[-1] and old and old[0]["role"] == "assistant"
    assert _pairs_intact(recent)


async def test_local_overflow_error_is_marked(monkeypatch):
    import httpx

    def handler(request):
        return httpx.Response(400, json={"error": {"message": "the request exceeds the available context size"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def up(base, timeout=3):
        return True

    monkeypatch.setattr(llm, "local_up", up)
    m = llm.OpenAICompat("local", "", "http://127.0.0.1:8080/v1", 30)
    with pytest.raises(llm.ModelError) as e:
        async for _ in m.stream("qwen4-35b", None, "sys", [{"role": "user", "text": "hi"}], []):
            pass
    assert llm.CONTEXT_OVERFLOW in str(e.value)
