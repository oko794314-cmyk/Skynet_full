"""The agent: one fast loop.

text → protocol? → quick command? → model with tools, step by step, until it answers.
No planner, no checker, no orchestrator. Every step is reported with its time.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable

from . import catalog, config, health, llm, memory, protocols, vault  # noqa: F401  catalog registers «capabilities»
from .tools import base

# Importing the modules registers their tools.
from .tools import browser, files, media, office, pc, reminders, screen, sysinfo, system, terminal, web, windows  # noqa: F401

Emit = Callable[[dict[str, Any]], Awaitable[None]]

DAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]

SYSTEM = """Ти Скайнет, особистий помічник на Windows-ПК людини. Говори українською, коротко і по-людськи.
Тека користувача: {home}. Дата й час: у рядку [Зараз …] в повідомленні людини.
Правила:
- Роби, а не розповідай. Якщо є інструмент для задачі, одразу клич його, без зайвих питань.
- Фільм чи серіал: play_film (сайт людини: {film_site}). YouTube: play_youtube (шукай українською). Музика/пауза: media_key.
- Свіжі факти, новини, ціни, розклади: web_search (максимум 2 рази на задачу; якщо цифри немає, fetch_page найкращого посилання). Не вигадуй, називай джерело.
- Презентація, таблиця, документ: make_presentation / make_spreadsheet / make_document, зміст придумай сам, якісно.
- Особисті вікна людини (її браузер, ключі, паролі, банк) не чіпай. Інтернет: web_search, fetch_page або свій browser_open.
- Кілька кнопок підряд (калькулятор, цифри): click_sequence одним викликом.
- Спершу шукай готовий інструмент (звук, яскравість, вікна, налаштування); мишка лише коли готового немає.
- Стан ПК міг змінитись після попередніх повідомлень: про відкриті вікна вір рядку «Відкриті вікна зараз», а не пам'яті.
- Вміст теки: list_folder. Питання про те, що на екрані чи в програмі: завжди спершу подивись (ui_elements або screenshot), ніколи з пам'яті.
- Екран, мишка, клавіатура: спершу ui_elements (дешево, текстом), screenshot коли треба картинка.
- Пам'ять: старі розмови в нотатках (memory_search, група misc); вдалий спосіб щось зробити запиши memory_write у «Знання/…».
- Звук: audio_devices показує пристрої й вибраний вихід. Яскравість: set_brightness. Налаштування Windows: open_settings. Блокування: lock_pc.
- Програми й вікна: open_app (кілька програм: кілька викликів одразу), window (згорнути все, закрити, перейти), type_text (друк у програму; він сам чекає вікно), press_keys.
- «Відкрий сайт / у браузері»: browser_open (людина має побачити сторінку); fetch_page лише щоб прочитати самому. Далі browser_click / browser_type за номерами.
- Рахуй через calculate. Нагадати: set_reminder. Копія/Кошик/zip/диск, процеси, термінал: more_tools, якщо інструмента немає.
- Якщо треба вибір людини (сеанси, варіанти), покажи короткий нумерований список і чекай відповіді.
- Ніколи не плати, не відправляй повідомлень і нічого не видаляй сам: доведи до кроку оплати/відправки і скажи людині.
- Після дії відповідай одним-двома реченнями: що зроблено. Результат бери з екрана (що реально показано), а не рахуй сам. Якщо інструмент дав помилку, спробуй інакше або чесно скажи.
{facts}"""


COMPUTER = """
Керування ПК (як людина за компом), цикл: подивись → одна-дві дії → перевір → далі.
- ui_elements (текст, дешево) або screenshot (картинка з номерами на кнопках). Клікай click_element n=номер; click за координатами, лише коли номера немає.
- Після кліку чи друку до результату додається свіжий огляд («Після дії подивився»): читай його, не вгадуй.
- Програма чи сторінка вантажиться: wait (window, text або stable=true), а не клік навмання.
- Поле: спершу клікни в нього, потім type_here. Пароль, код з SMS, картку вводить людина сама.
- «Вікно змінилось»: подивись знову. 2 невдалі спроби: зміни спосіб (клавіші, інше вікно) або скажи людині.
- Числа й текст: перевір на екрані, що введено саме те (усі цифри). Не так: очисти і введи знову.
- «Готово» лише тоді, коли результат видно на екрані."""


def system_prompt(cfg: dict[str, Any], groups: set[str] | None = None) -> str:
    f = memory.facts()
    facts = ("Що відомо про людину:\n" + "\n".join(f"- {x}" for x in f)) if f else ""
    from pathlib import Path

    text = SYSTEM.format(home=Path.home(),
                         film_site=cfg.get("film_site"), facts=facts)
    return text + COMPUTER if groups and "mouse" in groups else text


async def open_windows_note() -> str:
    """A cheap, true picture of the screen for each new message, so the model does not answer from memory."""
    try:
        from .tools import windows

        if not windows.IS_WIN:
            return ""
        ws = await asyncio.wait_for(asyncio.to_thread(windows.windows), 1.5)
        titles = [t for _, t, _ in ws if t != "Скайнет Лаб"][:12]
        return "\n[Відкриті вікна зараз: " + ("; ".join(titles) if titles else "немає") + "]"
    except Exception:
        return ""


def short(v: Any, n: int = 300) -> str:
    s = str(v)
    return s if len(s) <= n else s[:n] + "…"


# Tools outside "core" are sent to the model only when the request needs them:
# every tool description is paid for on every call, so a smaller list is cheaper and faster.
GROUPS: dict[str, set[str]] = {
    "browser": {"browser_open", "browser_read", "browser_click", "browser_type", "browser_key", "video_fullscreen", "exit_fullscreen"},
    "office": {"make_presentation", "make_spreadsheet", "make_document", "edit_spreadsheet", "read_file", "write_file"},
    "files": {"file_info", "make_folder", "copy_path", "move_path", "delete_path", "zip_files", "unzip_file",
              "disk_space", "largest_files", "download_file", "read_file", "write_file"},
    "mouse": {"click", "drag", "scroll", "type_here", "hover", "wait"},
    "system": {"system_info", "processes", "kill_process", "power", "network_info", "run_command", "clipboard", "lock_pc"},
    "reminders": {"set_reminder", "list_reminders", "cancel_reminder", "notify", "note"},
    "protocols": {"save_protocol", "list_protocols"},
    "misc": {"save_screenshot", "forget", "list_windows", "capabilities", "memory_read", "memory_list", "memory_search", "memory_write"},
}
GROUP_HELP = {
    "browser": "кнопки сайтів",
    "office": "pptx/xlsx/docx",
    "files": "копія, Кошик, zip, диск",
    "mouse": "клік, прокрутка, друк, чекати",
    "system": "ПК, процеси, мережа, термінал",
    "reminders": "нагадування, нотатки",
    "protocols": "протоколи",
    "misc": "скрін, вікна, що вмію, пам'ять",
}
KEYWORDS: dict[str, tuple[str, ...]] = {
    "browser": ("сайт", "сторінк", "http", "www", ".com", ".ua", "браузер", "замов", "купи", "квит", "форм", "зареєстр",
                "увійди", "логін", "кошик", "сеанс", "кіно"),
    "office": ("презентац", "слайд", "таблиц", "excel", "ексел", "документ", "word", "ворд", "звіт", "файл", "прочитай", "запиши"),
    "files": ("файл", "тек", "папк", "копі", "скопіюй", "перемісти", "перенеси", "перейменуй", "видали", "кошик", "архів",
              "zip", "розпакуй", "заархів", "місц", "диск", "великі", "найбільш", "скачай", "завантаж файл", "звільни"),
    "mouse": ("мишк", "клікн", "клацн", "натисн", "прокрут", "перетяг", "гортай", "введи", "впиши", "екран", "керуй",
              "наведи", "виділи", "заповни", "блокнот", "напиши в"),
    "system": ("процес", "диспетчер", "оперативн", "процесор", "cpu", "ram", "відеокарт", "gpu", "батаре", "заряд",
               "вимкни комп", "вимкни пк", "перезавантаж", "сон", "сплячий", "інтернет", "wifi", "wi-fi", "вайфай", " ip",
               "пінг", "команд", "термінал", "powershell", "cmd", "буфер", "скопійован", "характеристик", "систем",
               "зависл", "гальмує", "лагає", "навантаж", "температур", "заблокуй"),
    "reminders": ("нагада", "будильник", "таймер", "сповіщ", "нотатк", "запиши думку", "занотуй", "reminder"),
    "protocols": ("протокол", "сценарі", "режим"),
    "misc": ("скрін", "забудь", "вікна", "вмієш", "можеш", "можливост", "нотатк", "пам'ят", "памʼят", "запам", "згадай", "минулого разу", "раніше"),
}
TRIGGERS = {"screenshot": "mouse", "ui_elements": "mouse", "play_film": "browser", "play_youtube": "browser"}


def group_of(tool_name: str) -> str:
    for g, names in GROUPS.items():
        if tool_name in names:
            return g
    return "core"


def pick_groups(text: str, history: list[dict[str, Any]]) -> set[str]:
    low = text.lower()
    groups = {g for g, kws in KEYWORDS.items() if any(k in low for k in kws)}
    for m in history[-12:]:  # keep what this conversation has been using
        for c in m.get("calls", []) if m["role"] == "assistant" else []:
            g = group_of(c["name"])
            if g != "core":
                groups.add(g)
            if c["name"] in TRIGGERS:
                groups.add(TRIGGERS[c["name"]])
    return groups


def tool_schemas(groups: set[str]) -> list[dict[str, Any]]:
    wanted = set().union(*(GROUPS[g] for g in groups if g in GROUPS)) if groups else set()
    return [t.schema() for t in base.REGISTRY.values()
            if t.category != "internal" and (group_of(t.name) == "core" or t.name in wanted)
            or t.name == "more_tools"]


@base.tool("more_tools", "Додати групу інструментів: "
           + "; ".join(f"{g} ({h})" for g, h in GROUP_HELP.items()) + ".",
           {"group": {"type": "string", "enum": list(GROUPS)}}, ["group"], timeout=2, category="internal")
def more_tools(group: str) -> str:
    return "додано: " + ", ".join(sorted(GROUPS[group]))


# After these, Skynet looks at the screen by itself, so the model checks what really happened.
ACTIONS = {"click", "click_element", "click_sequence", "drag", "scroll", "type_here", "press_keys", "type_text",
           "hover", "open_app", "window"}
LOOKS = {"screenshot", "ui_elements"}


def look_mode(cfg: dict[str, Any], local: bool) -> str:
    mode = str(cfg.get("auto_look", "auto"))
    if mode == "auto":
        return "text" if local else "image"
    return mode if mode in ("text", "image") else "off"


def call_signature(name: str, args: dict[str, Any]) -> str:
    """Clicks a few pixels apart count as the same click: that is how a model gets stuck."""
    norm = {}
    for k, v in sorted(args.items()):
        norm[k] = round(v / 25) if isinstance(v, (int, float)) and k in ("x", "y", "x1", "y1", "x2", "y2") else v
    import json

    return name + json.dumps(norm, ensure_ascii=False, sort_keys=True, default=str)


class Agent:
    def __init__(self, model_factory: Callable[[dict[str, Any]], Any] | None = None):
        self.model_factory = model_factory or llm.Router
        self.history: list[dict[str, Any]] = []
        self.session_allowed = False
        self.pending: dict[str, asyncio.Future] = {}
        self.busy = asyncio.Lock()

    # ---- permissions ---------------------------------------------------------

    async def permit(self, t: base.Tool, args: dict[str, Any], emit: Emit, level: str | None = None) -> bool:
        level = level or base.level_for(t, args)
        if level == base.FREE:
            return True
        if level == base.SESSION and self.session_allowed:
            return True
        aid = uuid.uuid4().hex[:8]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[aid] = fut
        await emit({"type": "approve", "id": aid, "tool": t.name, "args": args, "level": level,
                    "session_ok": level == base.SESSION})
        try:
            answer = await asyncio.wait_for(fut, 180)
        except asyncio.TimeoutError:
            answer = "no"
        finally:
            self.pending.pop(aid, None)
        if answer == "session" and level == base.SESSION:
            self.session_allowed = True
        return answer in ("once", "session")

    def answer(self, aid: str, decision: str) -> bool:
        fut = self.pending.get(aid)
        if fut and not fut.done():
            fut.set_result(decision)
            return True
        return False

    # ---- steps -----------------------------------------------------------------

    async def call_tool(self, name: str, args: dict[str, Any], ctx: base.Context, emit: Emit,
                        trusted: bool = False) -> Any:
        """trusted: the person's own protocol or plain command; only ALWAYS-level actions still ask."""
        t = base.REGISTRY.get(name)
        sid = uuid.uuid4().hex[:8]
        await emit({"type": "step", "id": sid, "tool": name, "args": base.redact_any(args)})
        t0 = time.perf_counter()
        clean: dict[str, Any] | None = None
        level = base.FREE
        if t is None:
            out, ok = f"немає інструмента {name}", False
        else:
            try:  # check arguments before asking: the card must show what will really run
                clean = base.check_args(t, args)
                level = base.level_for(t, clean)
            except base.ToolError as e:
                out, ok = f"помилка: {e}", False
        if t is None or clean is None:
            pass
        elif not (trusted and level != base.ALWAYS) and not await self.permit(t, clean, emit, level):
            out, ok = "людина не дозволила", False
        else:
            try:
                out, ok = await base.run(t, clean, ctx), True
            except base.ToolError as e:
                out, ok = f"помилка: {e}", False
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                out, ok = f"помилка: {type(e).__name__}: {short(e, 200)}", False
        if isinstance(out, str) and out.startswith("помилка: зупинено"):
            base.STOP.set()
        ev = {"type": "step_done", "id": sid, "tool": name, "ok": ok, "ms": int((time.perf_counter() - t0) * 1000)}
        if isinstance(out, dict) and out.get("image"):
            import base64

            ev["image"] = base64.b64encode(out["image"]).decode()
            ev["result"] = short(out.get("text", ""), 600)
        else:
            ev["result"] = short(out, 600)
        await emit(ev)
        return out

    def _repair(self) -> None:
        """After a stop in the middle of a tool call, close the open calls so history stays valid."""
        if self.history and self.history[-1]["role"] == "assistant" and self.history[-1].get("calls"):
            self.history.append({"role": "tool", "results": [
                {"id": c["id"], "name": c["name"], "output": "скасовано людиною"} for c in self.history[-1]["calls"]]})

    def _trim_turns(self, turns: int) -> None:
        """Keeps the last `turns` requests word for word. Older ones are already in the vault's journal and
        come back through memory recall when they matter, so the model is not fed the whole day every call."""
        users = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        if turns > 0 and len(users) > turns:
            self.history = self.history[users[-turns]:]

    # ---- checkpoint: a long task survives a restart --------------------------------------

    @staticmethod
    def _checkpoint_path():
        return config.home() / "session.json"

    def save_checkpoint(self, task: str = "", open_: bool = False) -> None:
        import json

        hist = []
        for m in self.history[-60:]:
            m2 = {k: v for k, v in m.items() if k != "raw"}
            if m2["role"] == "tool":
                m2["results"] = [{k: v for k, v in r.items() if k != "image"} for r in m2["results"]]
            hist.append(m2)
        data = {"history": hist, "task": task if open_ else "", "open": open_, "time": time.time()}
        try:
            tmp = self._checkpoint_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), "utf-8")
            tmp.replace(self._checkpoint_path())
        except OSError:
            pass

    def load_checkpoint(self) -> str:
        """Restores the conversation after a restart. Returns the unfinished task's text, or ""."""
        import json

        try:
            data = json.loads(self._checkpoint_path().read_text("utf-8"))
        except (OSError, ValueError):
            return ""
        hist = data.get("history") or []
        if hist and hist[-1]["role"] == "assistant" and hist[-1].get("calls"):
            hist.append({"role": "tool", "results": [{"id": c["id"], "name": c["name"], "output": "перервано перезапуском"}
                                                     for c in hist[-1]["calls"]]})
        self.history = hist
        return str(data.get("task") or "") if data.get("open") else ""

    def _trim(self, keep: int = 40) -> None:
        if len(self.history) <= keep:
            return
        cut = len(self.history) - keep
        while cut < len(self.history) and self.history[cut]["role"] != "user":
            cut += 1  # start at a plain user message, never between a call and its result
        self.history = self.history[cut:]

    async def _fit_local(self, model: Any, name: str, system: str, tools: list[dict[str, Any]],
                         emit: Emit, share: float | None = None) -> None:
        """The local model holds 16K tokens: before it overflows, older turns become one short summary."""
        limit = int(llm.LOCAL_CTX * (share or llm.COMPACT_SHARE))
        if llm.estimate_tokens(system, self.history, tools) <= limit:
            return
        api = model._for("local") if hasattr(model, "_for") else model
        await emit({"type": "note", "text": "Стискаю старі повідомлення, щоб модель не переповнилась"})
        new = await llm.compact_history(api, llm.split_model(name)[1], system, self.history, tools, limit)
        if new is not None:
            self.history = new

    def _shrink_old_tools(self, limit: int = 300) -> None:
        """Earlier requests' tool outputs are cut short: they are paid for again on every new call."""
        for m in self.history:
            if m["role"] == "tool":
                for r in m["results"]:
                    r.pop("image", None)
                    if isinstance(r.get("output"), str) and len(r["output"]) > limit:
                        r["output"] = r["output"][:limit] + "…(скорочено)"

    def _drop_old_images(self) -> None:
        """Only the newest screenshot goes to the model: old ones would be paid for again on every step."""
        for m in self.history:
            if m["role"] == "tool":
                for r in m["results"]:
                    if r.pop("image", None) is not None:
                        r["output"] = f"{r['output']} (старий скрін прибрано)"

    def reset(self) -> None:
        self.history = []

    # ---- main ----------------------------------------------------------------

    async def handle(self, text: str, emit: Emit) -> None:
        async with self.busy:
            started = time.perf_counter()
            cfg = config.load()
            ctx = base.Context(cfg=cfg, emit=emit)
            base.STOP.clear()
            self.answer_text, self.used_tools, self.finished = "", [], True
            try:
                await self._handle(text, cfg, ctx, emit)
            except asyncio.CancelledError:
                self._repair()
                self.answer_text = self.answer_text or "(зупинено людиною)"
                await emit({"type": "stopped"})
                raise
            except llm.ModelError as e:
                self._repair()
                self.finished = False
                await emit({"type": "error", "text": str(e)})
            finally:
                self.save_checkpoint(text, open_=not self.finished)
                try:
                    if not protocols.match(text):
                        vault.log_task(text, self.answer_text, self.used_tools, cfg)
                except Exception:  # noqa: BLE001  the journal never breaks a task
                    pass
                await emit({"type": "end", "ms": int((time.perf_counter() - started) * 1000)})

    async def _handle(self, text: str, cfg: dict[str, Any], ctx: base.Context, emit: Emit) -> None:
        proto = protocols.match(text)
        if proto:
            await emit({"type": "route", "how": "протокол", "name": proto["name"]})
            failed = []
            for step in proto.get("steps", []):
                out = await self.call_tool(step["tool"], dict(step.get("args", {})), ctx, emit, trusted=True)
                if isinstance(out, str) and out.startswith(("помилка", "немає інструмента")):
                    failed.append(step["tool"])
            if failed:
                text = f"Протокол «{proto['name']}»: не вийшло {len(failed)} з {len(proto.get('steps', []))} ({', '.join(failed)}), решту зроблено."
            else:
                text = proto.get("say") or f"Протокол «{proto['name']}» виконано."
            await emit({"type": "text", "text": text})
            return

        q = protocols.quick(text)
        if q:
            await emit({"type": "route", "how": "швидка команда"})
            outs = []
            for name, args in q:
                res = str(await self.call_tool(name, args, ctx, emit, trusted=True))
                outs.append(res if name == "capabilities" else res[:200])
            out = "; ".join(outs)
            await emit({"type": "text", "text": out[:1].upper() + out[1:]})
            return

        self._repair()
        self._trim_turns(int(cfg.get("history_turns", 6)) - 1)  # plus the new one = history_turns
        self._shrink_old_tools()
        now = datetime.now()  # in the message, not the system prompt: a stable prompt keeps the local model's cache
        note = f"\n[Зараз {DAYS[now.weekday()]}, {now:%d.%m.%Y %H:%M}]" + await open_windows_note()
        try:
            note += await asyncio.wait_for(asyncio.to_thread(vault.recall, text, cfg), 2)
            if not any(m["role"] == "user" for m in self.history):
                recent = await asyncio.to_thread(vault.recent_journal, cfg, 5)
                if recent:
                    note += "\n[Останнє з журналу:\n" + recent + "]"
        except Exception:  # noqa: BLE001
            pass
        from .tools import screen as screen_mod

        screen_mod._state["coord"] = cfg.get("coord_mode", "pixels")
        self.history.append({"role": "user", "text": text + note})
        model = self.model_factory(cfg)
        groups = pick_groups(text, self.history)
        name, level = cfg["chat_model"], cfg.get("chat_thinking") or None
        heavy = False
        switched = False
        seen: dict[str, int] = {}
        overflow_retry = False
        net_retries = 0
        max_steps = int(cfg.get("max_steps", 30))
        for step in range(max_steps):
            if base.STOP.is_set():
                self.answer_text = "(зупинено людиною)"
                await emit({"type": "stopped"})
                return
            if step >= 8 and health.battery_too_low(cfg):
                self.finished = False
                msg = (f"Батарея {health.battery()[0]}%: зупинився, щоб ноут не вимкнувся посеред задачі. "
                       "Постав на зарядку і скажи «продовжуй».")
                self.answer_text = msg
                await emit({"type": "text", "text": msg})
                return
            if llm.split_model(name)[0] == "local":
                alt = await health.before_local(cfg, emit)
                if alt:
                    name, level = alt, cfg.get("task_thinking") or None
            local = llm.split_model(name)[0] == "local"
            ctx.extra["local"] = local
            system = system_prompt(cfg, groups)
            if local and "mouse" in groups and (level or "") not in ("medium", "high"):
                # Benchmark 2026-12-16: without thinking the local Qwen misjudged windows and invented coordinates;
                # thinking «medium» fixed checking the screen. Chat and simple tasks keep it off (speed).
                level = cfg.get("local_screen_thinking") or "medium"
            if local:
                await self._fit_local(model, name, system, tool_schemas(groups), emit)
            await emit({"type": "model", "model": name, "thinking": level})
            t0 = time.perf_counter()
            first = None
            turn: llm.Turn | None = None
            try:
                async for ev in model.stream(name, level, system, self.history, tool_schemas(groups)):
                    if ev["type"] == "text":
                        chunk = ev["text"]
                        if first is None:
                            chunk = chunk.lstrip()
                            if not chunk:
                                continue
                            first = time.perf_counter()
                        await emit({"type": "text", "text": chunk})
                    elif ev["type"] == "retry":
                        await emit({"type": "note", "text": ev["reason"]})
                    elif ev["type"] == "done":
                        turn = ev["turn"]
            except llm.ModelError as e:
                # Free keys have a separate limit per model: the other model usually still answers.
                msg = str(e)
                if llm.CONTEXT_OVERFLOW in msg and not overflow_retry:
                    overflow_retry = True  # the estimate was too low: fold harder and ask once more
                    await self._fit_local(model, name, system, tool_schemas(groups), emit, share=0.4)
                    continue
                if ("зв'язку" in msg or "не відповіла" in msg or "обрив" in msg) and net_retries < 3:
                    net_retries += 1  # all-day work: a dropped connection waits and tries again
                    wait_s = (5, 15, 40)[net_retries - 1]
                    await emit({"type": "note", "text": f"{msg[:80]}. Спробую ще раз через {wait_s} с"})
                    await asyncio.sleep(wait_s)
                    continue
                if not switched and ("overloaded" in msg or "немає моделі" in msg):
                    switched = True
                    other = (cfg["task_model"], cfg.get("task_thinking")) if name == cfg["chat_model"] else \
                        (cfg["chat_model"], cfg.get("chat_thinking"))
                    if other[0] != name:
                        await emit({"type": "note", "text": f"{name}: {msg[:80]}. Перемикаюсь на {other[0]}"})
                        name, level = other[0], other[1] or None
                        continue
                raise
            assert turn is not None
            provider = llm.split_model(name)[0]
            for c in turn.calls:
                c["id"] = c.get("id") or llm.make_call_id()
            self.history.append({"role": "assistant", "text": turn.text, "calls": turn.calls,
                                 "raw": turn.raw, "provider": provider})
            await emit({"type": "model_done", "model": name, "ms": int((time.perf_counter() - t0) * 1000),
                        "first_ms": int(((first or time.perf_counter()) - t0) * 1000), "usage": turn.usage,
                        "calls": [c["name"] for c in turn.calls]})
            if not turn.calls:
                self.answer_text = turn.text
                failed = self._last_failure()
                if failed:  # honesty check without the model: a failed last step is shown, whatever the answer says
                    await emit({"type": "note", "text": f"⚠ Останній крок не вдався: {failed}"})
                self._trim()
                return
            results = []
            for call in turn.calls:
                sig = call_signature(call["name"], call["args"])
                seen[sig] = seen.get(sig, 0) + 1
                searches = sum(v for k, v in seen.items() if k.startswith("web_search"))
                if call["name"] == "web_search" and searches > 3:
                    out = "НЕ виконано: забагато пошуків. Відкрий найкраще посилання через fetch_page або відповідай з того, що є."
                    await emit({"type": "note", "text": "Зупинив зайві пошуки"})
                elif seen[sig] >= 3 and call["name"] not in ("screenshot", "ui_elements", "browser_read", "list_windows"):
                    out = ("НЕ виконано: це вже третя однакова спроба. Не повторюй. Зміни підхід "
                           "(інший інструмент, ui_elements замість кліків навмання) або чесно скажи людині, що не вийшло.")
                    await emit({"type": "note", "text": f"Зупинив повтор: {call['name']} утретє"})
                else:
                    out = await self.call_tool(call["name"], call["args"], ctx, emit)
                r: dict[str, Any] = {"id": call["id"], "name": call["name"]}
                if isinstance(out, dict) and out.get("image"):
                    r["output"], r["image"] = out.get("text", "скрін"), out["image"]
                else:
                    r["output"] = out if isinstance(out, (str, dict)) else str(out)
                results.append(r)
                self.used_tools.append(call["name"])
                if base.STOP.is_set():
                    break
                t = base.REGISTRY.get(call["name"])
                heavy = heavy or bool(t and t.heavy)
                if call["name"] == "more_tools" and call["args"].get("group") in GROUPS:
                    groups.add(call["args"]["group"])
                if call["name"] in TRIGGERS:
                    groups.add(TRIGGERS[call["name"]])
            if base.STOP.is_set():  # Stop pressed inside a tool: close the open calls and end here
                done = {r["id"] for r in results}
                results += [{"id": c["id"], "name": c["name"], "output": "скасовано людиною"} for c in turn.calls if c["id"] not in done]
                self.history.append({"role": "tool", "results": results})
                self.answer_text = "(зупинено людиною)"
                await emit({"type": "stopped"})
                return
            await self._auto_look(turn.calls, results, cfg, local, emit)
            if any(r.get("image") for r in results):
                self._drop_old_images()
            self.history.append({"role": "tool", "results": results})
            self.save_checkpoint(text, open_=True)
            if heavy and name == cfg["chat_model"]:
                name, level = cfg["task_model"], cfg.get("task_thinking") or None
        self.finished = False
        self.answer_text = f"Зупинився після {max_steps} кроків. Скажи «продовжуй», і я продовжу з цього місця."
        await emit({"type": "text", "text": self.answer_text})

    def _last_failure(self) -> str:
        """The error of the newest tool step of this request, if it failed and nothing after it succeeded."""
        for m in reversed(self.history[:-1]):
            if m["role"] == "user":
                return ""
            if m["role"] == "tool":
                outs = [r for r in m["results"] if isinstance(r.get("output"), str)]
                bad = [r for r in outs if r["output"].startswith(("помилка", "НЕ виконано", "людина не дозволила"))]
                if bad and len(bad) == len(m["results"]):
                    return f"{bad[-1]['name']}: {short(bad[-1]['output'], 140)}"
                return ""
        return ""

    async def _auto_look(self, calls: list[dict[str, Any]], results: list[dict[str, Any]], cfg: dict[str, Any],
                         local: bool, emit: Emit) -> None:
        """After a click or typing: wait for the screen to settle and attach a fresh look to the last action's result."""
        names = [c["name"] for c in calls]
        acted = [i for i, n in enumerate(names) if n in ACTIONS]
        if not acted or any(n in LOOKS for n in names[acted[-1] + 1:]):
            return
        r = results[acted[-1]] if acted[-1] < len(results) else None
        mode = look_mode(cfg, local)
        if r is None or mode == "off":
            return

        if not (screen.IS_WIN or screen._has_display()):
            return
        sid = uuid.uuid4().hex[:8]
        await emit({"type": "step", "id": sid, "tool": "огляд", "args": {"як": mode}})
        t0 = time.perf_counter()
        ev: dict[str, Any] = {"type": "step_done", "id": sid, "tool": "огляд", "ok": True}
        try:
            await asyncio.wait_for(asyncio.to_thread(screen.settle), 4)
            if mode == "image":
                obs = await asyncio.wait_for(asyncio.to_thread(screen.observe, True, local), 15)
                r["image"] = obs["image"]
                seen = obs["text"]
                import base64

                ev["image"] = base64.b64encode(obs["image"]).decode()
            else:
                seen = await asyncio.wait_for(asyncio.to_thread(screen._ui_elements), 12)
            seen = base.redact(seen)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            seen, ev["ok"] = f"не вдалось: {short(e, 120)}", False
        if len(seen) > 2500:
            seen = seen[:2500] + "…"
        r["output"] = f"{r['output']}\n[Після дії подивився] {seen}"
        ev["result"] = short(seen, 300)
        ev["ms"] = int((time.perf_counter() - t0) * 1000)
        await emit(ev)
