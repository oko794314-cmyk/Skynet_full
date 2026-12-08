"""Skynet's own browser (Playwright + Chrome with a separate profile).

The model never clicks by pixels: it reads a numbered list of the page's
buttons, links and fields, and clicks by number.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from .. import config
from .base import Context, FREE, SESSION, ToolError, tool

_pw = None
_ctx = None
_page = None
_lock = asyncio.Lock()
block_popups = False

SNAPSHOT_JS = r"""
(prefix) => {
  const sel = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=tab],[role=menuitem],[onclick],video,iframe,[tabindex]:not([tabindex="-1"])';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    if (r.bottom < -200 || r.top > innerHeight * 3) continue;
    const ref = prefix + (++n);
    el.setAttribute('data-sky', ref);
    const tag = el.tagName.toLowerCase();
    let label = (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder || el.title || el.alt || '').trim().replace(/\s+/g, ' ');
    if (tag === 'iframe') label = 'плеєр/вставка ' + Math.round(r.width) + 'x' + Math.round(r.height);
    if (tag === 'video') label = 'відео ' + Math.round(r.width) + 'x' + Math.round(r.height);
    if (!label && tag !== 'input') continue;
    const kind = tag === 'a' ? 'посилання' : tag === 'input' ? ('поле ' + (el.type || '')) : tag;
    out.push('[' + ref + '] ' + kind + ' «' + label.slice(0, 70) + '»');
    if (out.length >= 70) break;
  }
  return out;
}
"""


async def page():
    """The current page of Skynet's browser, started on first use."""
    global _pw, _ctx, _page
    async with _lock:
        if _ctx is not None and _page is not None and not _page.is_closed():
            return _page
        if _ctx is None:
            from playwright.async_api import async_playwright

            cfg = config.load()
            profile = config.home() / "browser-profile"
            _pw = await async_playwright().start()
            channel = cfg.get("browser_channel") or "chrome"
            kwargs: dict[str, Any] = dict(headless=False, no_viewport=True,
                                          args=["--start-maximized", "--autoplay-policy=no-user-gesture-required"],
                                          ignore_default_args=["--enable-automation"])
            exe = os.environ.get("SKYNET_BROWSER_PATH")
            if exe:
                kwargs["executable_path"] = exe
            try:
                _ctx = await _pw.chromium.launch_persistent_context(str(profile), channel=None if channel == "chromium" or exe else channel, **kwargs)
            except Exception:
                # Chrome missing: try Edge, which every Windows has.
                _ctx = await _pw.chromium.launch_persistent_context(str(profile), channel="msedge", **kwargs)
            _ctx.on("page", _on_new_page)
            _ctx.on("close", _on_close)
        pages = [p for p in _ctx.pages if not p.is_closed()]
        _page = pages[-1] if pages else await _ctx.new_page()
        return _page


def _on_close(*_: Any) -> None:
    global _ctx, _page
    _ctx, _page = None, None


def _on_new_page(p) -> None:
    global _page
    if block_popups:
        asyncio.ensure_future(p.close())
    else:
        _page = p


async def goto(url: str, wait: str = "domcontentloaded"):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    p = await page()
    try:
        await p.goto(url, wait_until=wait, timeout=25000)
    except Exception as e:
        if "Timeout" not in str(e):
            raise ToolError(f"не відкрилось: {str(e)[:150]}") from None
    await p.bring_to_front()
    return p


async def snapshot(p=None, text_chars: int = 1500) -> str:
    p = p or await page()
    lines = [f"Сторінка: {await p.title()} — {p.url}"]
    for i, fr in enumerate(p.frames):
        try:
            items = await asyncio.wait_for(fr.evaluate(SNAPSHOT_JS, "" if i == 0 else f"f{i}-"), 4)
        except Exception:
            continue
        if items:
            if i:
                lines.append(f"— у вставці {i} ({fr.url[:60]}):")
            lines.extend(items)
    try:
        text = await asyncio.wait_for(p.evaluate("document.body ? document.body.innerText : ''"), 4)
        text = " ".join(text.split())[:text_chars]
        lines.append("Текст: " + text)
    except Exception:
        pass
    return "\n".join(lines)


async def locate(ref: str):
    p = await page()
    for fr in p.frames:
        loc = fr.locator(f'[data-sky="{ref}"]')
        try:
            if await loc.count():
                return loc.first
        except Exception:
            continue
    raise ToolError(f"немає елемента [{ref}], зроби browser_read ще раз")


@tool("browser_open", "Відкрити сайт у браузері Скайнета і показати його кнопки/поля з номерами.",
      {"url": {"type": "string"}}, ["url"], heavy=True, timeout=40)
async def browser_open(url: str) -> str:
    p = await goto(url)
    await asyncio.sleep(1.0)
    return await snapshot(p)


@tool("browser_read", "Показати поточну сторінку браузера Скайнета: кнопки, посилання, поля з номерами і текст.",
      {}, [], heavy=True, timeout=20)
async def browser_read() -> str:
    return await snapshot()


@tool("browser_click", "Натиснути елемент сторінки за номером з browser_read.",
      {"ref": {"type": "string", "description": "номер, напр. 12 або f1-3"}}, ["ref"], heavy=True, timeout=25)
async def browser_click(ref: str) -> str:
    loc = await locate(ref.strip("[] "))
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
        await loc.click(timeout=6000)
    except Exception:
        await loc.click(timeout=4000, force=True)
    await asyncio.sleep(1.2)
    return await snapshot()


@tool("browser_type", "Ввести текст у поле за номером; submit=true натискає Enter.",
      {"ref": {"type": "string"}, "text": {"type": "string"}, "submit": {"type": "boolean"}},
      ["ref", "text"], heavy=True, timeout=25)
async def browser_type(ref: str, text: str, submit: bool = False) -> str:
    loc = await locate(ref.strip("[] "))
    await loc.fill(text, timeout=6000)
    if submit:
        await loc.press("Enter")
        await asyncio.sleep(1.5)
    return await snapshot()


@tool("browser_key", "Натиснути клавішу в браузері Скайнета (Enter, Escape, Space, f, ArrowRight…).",
      {"key": {"type": "string"}}, ["key"], timeout=10)
async def browser_key(key: str) -> str:
    p = await page()
    await p.keyboard.press(key)
    return f"натиснув {key}"


# ---- Full screen video -------------------------------------------------------

FILL_JS = r"""
(ref) => {
  const el = document.querySelector('[data-sky-player]') || (ref ? document.querySelector('[data-sky="'+ref+'"]') : null);
  if (!el) return false;
  el.setAttribute('data-sky-player', '1');
  el.setAttribute('allow', (el.getAttribute('allow') || '') + '; autoplay; fullscreen');
  Object.assign(el.style, {position: 'fixed', left: '0', top: '0', width: '100vw', height: '100vh',
    zIndex: '2147483647', background: '#000', margin: '0', border: '0', maxWidth: 'none', maxHeight: 'none'});
  document.documentElement.style.overflow = 'hidden';
  return true;
}
"""

BIGGEST_PLAYER_JS = r"""
() => {
  let best = null, area = 0;
  for (const el of document.querySelectorAll('video, iframe')) {
    const r = el.getBoundingClientRect();
    const a = r.width * r.height;
    if (r.width < 250 || r.height < 140) continue;
    const src = (el.src || '').toLowerCase();
    if (/ads|banner|doubleclick|googlesyndication/.test(src)) continue;
    if (a > area) { area = a; best = el; }
  }
  if (!best) return false;
  best.scrollIntoView({block: 'center'});
  best.setAttribute('data-sky-player', '1');
  return true;
}
"""

PLAYING_JS = r"""
() => Array.from(document.querySelectorAll('video')).some(v => !v.paused && v.readyState > 2 && v.currentTime > 0)
"""


async def window_state(p, state: str) -> None:
    """state: fullscreen | normal | maximized (browser window via CDP)."""
    try:
        cdp = await p.context.new_cdp_session(p)
        info = await cdp.send("Browser.getWindowForTarget")
        if state == "fullscreen":
            await cdp.send("Browser.setWindowBounds", {"windowId": info["windowId"], "bounds": {"windowState": "normal"}})
        await cdp.send("Browser.setWindowBounds", {"windowId": info["windowId"], "bounds": {"windowState": state}})
        await cdp.detach()
    except Exception:
        pass


async def is_playing(p) -> bool:
    for fr in p.frames:
        try:
            if await asyncio.wait_for(fr.evaluate(PLAYING_JS), 3):
                return True
        except Exception:
            continue
    return False


async def play_fullscreen(p, settle: float = 2.0) -> str:
    """Find the biggest player on the page, make it fill the screen and start it."""
    found = False
    for _ in range(6):
        try:
            found = await p.evaluate(BIGGEST_PLAYER_JS)
        except Exception:
            found = False
        if found:
            break
        await asyncio.sleep(1.0)
    if not found:
        raise ToolError("на сторінці не знайшов плеєра")
    await p.evaluate(FILL_JS, None)
    await window_state(p, "fullscreen")
    await asyncio.sleep(settle)
    vw = await p.evaluate("[innerWidth, innerHeight]")
    cx, cy = vw[0] / 2, vw[1] / 2
    for attempt in range(4):
        if await is_playing(p):
            return "грає на весь екран"
        await p.mouse.click(cx, cy)  # a real click: players accept it as the user's gesture
        await asyncio.sleep(2.5)
        if attempt == 1:
            for fr in p.frames:  # some players hide the video behind a poster: start it directly
                try:
                    await fr.evaluate("() => { const v = document.querySelector('video'); if (v) { v.muted = false; v.play(); } }")
                except Exception:
                    pass
    if await is_playing(p):
        return "грає на весь екран"
    return "плеєр розгорнуто на весь екран, але не бачу, що відео пішло (може, реклама або вибір серії)"


@tool("video_fullscreen", "Розгорнути відео на поточній сторінці браузера Скайнета на весь екран і запустити.",
      {}, [], timeout=45)
async def video_fullscreen() -> str:
    return await play_fullscreen(await page())


@tool("exit_fullscreen", "Вийти з повного екрана в браузері Скайнета.", {}, [], timeout=10)
async def exit_fullscreen() -> str:
    p = await page()
    await window_state(p, "maximized")
    return "вийшов з повного екрана"
