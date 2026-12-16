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

from . import catalog, config, llm, memory, protocols  # noqa: F401  catalog registers «capabilities»
from .tools import base

# Importing the modules registers their tools.
from .tools import browser, files, media, office, pc, reminders, screen, sysinfo, system, terminal, web, windows  # noqa: F401

Emit = Callable[[dict[str, Any]], Awaitable[None]]

DAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]

SYSTEM = """Ти Скайнет, особистий помічник на Windows-ПК людини. Говори українською, коротко і по-людськи.
Зараз {now}. Тека користувача: {home}.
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
- Екран, мишка, клавіатура: спершу ui_elements (дешево, текстом) і click_element за назвою; screenshot лише коли без картинки не зрозуміти; click/scroll/drag за координатами скріну; type_here друкує в поле під курсором. Після дії перевір результат (ui_elements або screenshot), перш ніж казати «готово».
- Звук: audio_devices показує пристрої й вибраний вихід. Яскравість: set_brightness. Налаштування Windows: open_settings. Блокування: lock_pc.
- Програми й вікна: open_app (кілька програм: кілька викликів одразу), window (згорнути все, закрити, перейти), type_text (друк у програму; він сам чекає вікно), press_keys.
- Невідомий сайт: browser_open, далі browser_click / browser_type за номерами елементів.
- Рахуй через calculate. Нагадати: set_reminder. Копія/Кошик/zip/диск, процеси, термінал: more_tools, якщо інструмента немає.
- Якщо треба вибір людини (сеанси, варіанти), покажи короткий нумерований список і чекай відповіді.
- Ніколи не плати, не відправляй повідомлень і нічого не видаляй сам: доведи до кроку оплати/відправки і скажи людині.
- Після дії відповідай одним-двома реченнями: що зроблено. Результат бери з екрана (що реально показано), а не рахуй сам. Якщо інструмент дав помилку, спробуй інакше або чесно скажи.
{facts}"""


def system_prompt(cfg: dict[str, Any]) -> str:
    now = datetime.now()
    f = memory.facts()
    facts = ("Що відомо про людину:\n" + "\n".join(f"- {x}" for x in f)) if f else ""
    from pathlib import Path

    return SYSTEM.format(now=f"{DAYS[now.weekday()]}, {now:%d.%m.%Y %H:%M}", home=Path.home(),
                         film_site=cfg.get("film_site"), facts=facts)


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
    "mouse": {"click", "drag", "scroll", "type_here"},
    "system": {"system_info", "processes", "kill_process", "power", "network_info", "run_command", "clipboard", "lock_pc"},
    "reminders": {"set_reminder", "list_reminders", "cancel_reminder", "notify", "note"},
    "protocols": {"save_protocol", "list_protocols"},
    "misc": {"save_screenshot", "forget", "list_windows", "capabilities"},
}
GROUP_HELP = {
    "browser": "кнопки сайтів",
    "office": "pptx/xlsx/docx",
    "files": "копія, Кошик, zip, диск",
    "mouse": "клік, прокрутка, друк",
    "system": "ПК, процеси, мережа, термінал",
    "reminders": "нагадування, нотатки",
    "protocols": "протоколи",
    "misc": "скрін, вікна, що вмію",
}
KEYWORDS: dict[str, tuple[str, ...]] = {
    "browser": ("сайт", "сторінк", "http", "www", ".com", ".ua", "браузер", "замов", "купи", "квит", "форм", "зареєстр",
                "увійди", "логін", "кошик", "сеанс", "кіно"),
    "office": ("презентац", "слайд", "таблиц", "excel", "ексел", "документ", "word", "ворд", "звіт", "файл", "прочитай", "запиши"),
    "files": ("файл", "тек", "папк", "копі", "скопіюй", "перемісти", "перенеси", "перейменуй", "видали", "кошик", "архів",
              "zip", "розпакуй", "заархів", "місц", "диск", "великі", "найбільш", "скачай", "завантаж файл", "звільни"),
    "mouse": ("мишк", "клікн", "клацн", "натисн", "прокрут", "перетяг", "гортай", "введи", "впиши"),
    "system": ("процес", "диспетчер", "оперативн", "процесор", "cpu", "ram", "відеокарт", "gpu", "батаре", "заряд",
               "вимкни комп", "вимкни пк", "перезавантаж", "сон", "сплячий", "інтернет", "wifi", "wi-fi", "вайфай", " ip",
               "пінг", "команд", "термінал", "powershell", "cmd", "буфер", "скопійован", "характеристик", "систем",
               "зависл", "гальмує", "лагає", "навантаж", "температур", "заблокуй"),
    "reminders": ("нагада", "будильник", "таймер", "сповіщ", "нотатк", "запиши думку", "занотуй", "reminder"),
    "protocols": ("протокол", "сценарі", "режим"),
    "misc": ("скрін", "забудь", "вікна", "вмієш", "можеш", "можливост"),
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
        await emit({"type": "step", "id": sid, "tool": name, "args": args})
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
            try:
                await self._handle(text, cfg, ctx, emit)
            except asyncio.CancelledError:
                self._repair()
                await emit({"type": "stopped"})
                raise
            except llm.ModelError as e:
                self._repair()
                await emit({"type": "error", "text": str(e)})
            finally:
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
        self._shrink_old_tools()
        self.history.append({"role": "user", "text": text + await open_windows_note()})
        model = self.model_factory(cfg)
        system = system_prompt(cfg)
        groups = pick_groups(text, self.history)
        name, level = cfg["chat_model"], cfg.get("chat_thinking") or None
        heavy = False
        switched = False
        seen: dict[str, int] = {}
        overflow_retry = False
        for step in range(int(cfg.get("max_steps", 15))):
            if llm.split_model(name)[0] == "local":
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
                t = base.REGISTRY.get(call["name"])
                heavy = heavy or bool(t and t.heavy)
                if call["name"] == "more_tools" and call["args"].get("group") in GROUPS:
                    groups.add(call["args"]["group"])
                if call["name"] in TRIGGERS:
                    groups.add(TRIGGERS[call["name"]])
            if any(r.get("image") for r in results):
                self._drop_old_images()
            self.history.append({"role": "tool", "results": results})
            if heavy and name == cfg["chat_model"]:
                name, level = cfg["task_model"], cfg.get("task_thinking") or None
        await emit({"type": "text", "text": "Зупинився: забагато кроків. Скажи, що робити далі."})
