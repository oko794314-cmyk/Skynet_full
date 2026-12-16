"""Local server for Skynet Lab: one page, one WebSocket. Listens on 127.0.0.1 only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from . import catalog, config, health, llm, protocols
from .agent import Agent
from .tools import base, reminders, sysinfo

LAB = Path(__file__).parent / "lab"
ALLOWED_ORIGINS = ("http://127.0.0.1", "http://localhost")

app = FastAPI(title="Skynet")


@app.on_event("startup")
async def warm_up() -> None:
    # Build the list of programs in the background, so the first "відкрий …" is instant.
    from .tools import pc

    asyncio.get_running_loop().run_in_executor(None, pc.app_index)
    global reminder_task, unfinished
    reminder_task = asyncio.create_task(reminders.loop(fire_reminder))
    unfinished = agent.load_checkpoint()  # the conversation (and an unfinished task) survive a restart
    loop = asyncio.get_running_loop()
    hotkey = config.load().get("stop_hotkey") or ""
    if hotkey:
        try:
            health.start_hotkey(hotkey, lambda: loop.call_soon_threadsafe(stop_all))
        except ValueError:
            pass


def stop_all() -> None:
    """Stop button, Stop hotkey or the mouse corner: everything ends, nothing waits for the model."""
    base.STOP.set()
    if task and not task.done():
        task.cancel()
    for aid in list(agent.pending):
        agent.answer(aid, "no")


async def fire_reminder(r: dict[str, Any]) -> None:
    """A reminder came due: the corner notification, a sound, and a card in the Lab."""
    title = "⏰ Нагадування" + (" (пропущене, поки Скайнет був закритий)" if r.get("missed") else "")
    await broadcast({"type": "reminder", "title": title, "text": r["text"], "id": r.get("id")})
    await asyncio.to_thread(sysinfo.toast, title, r["text"])


reminder_task: asyncio.Task | None = None
unfinished = ""
agent = Agent()
sockets: set[WebSocket] = set()
task: asyncio.Task | None = None


def origin_ok(origin: str | None) -> bool:
    # Pages from other sites must not be able to drive the PC through this server.
    if not origin:
        return True
    return any(origin == o or origin.startswith(o + ":") for o in ALLOWED_ORIGINS)


async def broadcast(ev: dict[str, Any]) -> None:
    data = json.dumps(ev, ensure_ascii=False, default=str)
    for ws in list(sockets):
        try:
            await ws.send_text(data)
        except Exception:
            sockets.discard(ws)


@app.get("/")
async def index():
    return FileResponse(LAB / "index.html")


@app.get("/settings")
async def get_settings():
    return config.public(config.load())


@app.post("/settings")
async def post_settings(request: Request):
    if not origin_ok(request.headers.get("origin")):
        raise HTTPException(403)
    body = await request.json()
    # masked keys coming back from the form are left as they are
    body = {k: v for k, v in body.items() if not (k.endswith("_key") and str(v).startswith("…"))}
    return config.public(config.save(body))


@app.get("/models")
async def models():
    try:
        return {"models": await llm.list_models(config.load())}
    except Exception as e:  # noqa: BLE001
        return {"models": [], "error": str(e)[:200]}


@app.get("/tools")
async def tools():
    return [{"name": t.name, "description": t.description, "level": t.level, "category": t.category}
            for t in base.REGISTRY.values()]


@app.get("/catalog")
async def get_catalog():
    return catalog.as_json()


@app.get("/protocols")
async def get_protocols():
    return protocols.load()


async def run_text(text: str) -> None:
    global task

    async def go():
        try:
            await agent.handle(text, broadcast)
        except asyncio.CancelledError:
            pass

    if task and not task.done():
        await broadcast({"type": "note", "text": "Ще виконую попередню задачу. Натисни «Стоп», щоб перервати."})
        return
    await broadcast({"type": "user", "text": text})
    base.STOP.clear()
    task = asyncio.create_task(go())


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    global unfinished
    if not origin_ok(ws.headers.get("origin")):
        await ws.close(code=1008)
        return
    await ws.accept()
    sockets.add(ws)
    cfg = config.load()
    await ws.send_text(json.dumps({"type": "hello", "has_key": bool(cfg["gemini_key"] or cfg["coarena_key"]
                                                                    or cfg["chat_model"].startswith("local/")),
                                   "chat_model": cfg["chat_model"], "task_model": cfg["task_model"],
                                   "unfinished": unfinished, "stop_hotkey": cfg.get("stop_hotkey", ""),
                                   "health": health.status()}, ensure_ascii=False))
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            kind = msg.get("type")
            if kind == "say" and str(msg.get("text", "")).strip():
                await run_text(str(msg["text"]).strip())
            elif kind == "stop":
                stop_all()
            elif kind == "resume":
                if unfinished:
                    text, unfinished = unfinished, ""
                    await run_text(f"Продовжуй незавершену задачу: «{text}». Спершу подивись, що зараз на екрані.")
            elif kind == "approve":
                agent.answer(str(msg.get("id")), str(msg.get("decision")))
            elif kind == "reset":
                agent.reset()
                agent.session_allowed = False
                await broadcast({"type": "reset"})
    except WebSocketDisconnect:
        pass
    finally:
        sockets.discard(ws)
