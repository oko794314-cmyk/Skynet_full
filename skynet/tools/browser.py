"""Skynet's own browser (Playwright + Chrome with a separate profile).

The model never clicks by pixels: it reads a numbered list of the page's
buttons, links and fields, and clicks by number.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from .. import config
from .base import ALWAYS, STOP, Stopped, ToolError, tool, section

section(__name__, "web")

_pw = None
_ctx = None
_page = None
_lock = asyncio.Lock()
block_popups = False
_labels: dict[str, str] = {}  # ref -> label from the last snapshot, for the send/pay/delete check
_last_url = ""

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


async def settle(p=None, max_wait: float = 8.0) -> None:
    """Waits for the page instead of a fixed pause: loaded, network quiet, and the text stopped changing."""
    p = p or await page()
    loop = asyncio.get_running_loop()
    end = loop.time() + max_wait
    try:
        await p.wait_for_load_state("load", timeout=int(max_wait * 1000))
    except Exception:
        pass
    try:
        await p.wait_for_load_state("networkidle", timeout=2500)
    except Exception:
        pass
    prev = -1
    while loop.time() < end:
        if STOP.is_set():
            raise Stopped("зупинено людиною (Стоп)")
        try:
            n = await asyncio.wait_for(p.evaluate("document.body ? document.body.innerText.length : 0"), 2)
        except Exception:
            return
        if n == prev and n > 0:
            return
        prev = n
        await asyncio.sleep(0.4)


SEND_SITES = re.compile(r"web\.telegram|mail\.google|outlook\.|web\.whatsapp|messenger\.com|discord\.com|instagram\.com/direct|"
                        r"viber|slack\.com|teams\.microsoft|x\.com/messages|facebook\.com/messages", re.I)


def _danger_click(args: dict[str, Any]) -> str | None:
    from .screen import risky

    return ALWAYS if risky(_labels.get(str(args.get("ref", "")).strip("[] "), "")) else None


def _danger_type(args: dict[str, Any]) -> str | None:
    return ALWAYS if args.get("submit") and SEND_SITES.search(_last_url) else None


async def snapshot(p=None, text_chars: int = 1500) -> str:
    global _last_url
    p = p or await page()
    _last_url = p.url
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
            for it in items:
                m = re.match(r"\[([^\]]+)\] (.*)", it)
                if m:
                    _labels[m.group(1)] = m.group(2)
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
    await settle(p)
    return await snapshot(p)


@tool("browser_read", "Показати поточну сторінку браузера Скайнета: кнопки, посилання, поля з номерами і текст.",
      {}, [], heavy=True, timeout=20)
async def browser_read() -> str:
    return await snapshot()


@tool("browser_click", "Натиснути елемент сторінки за номером з browser_read. Сам чекає, поки сторінка догрузиться.",
      {"ref": {"type": "string", "description": "номер, напр. 12 або f1-3"}}, ["ref"], heavy=True, timeout=30,
      danger=_danger_click)
async def browser_click(ref: str) -> str:
    loc = await locate(ref.strip("[] "))
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
        await loc.click(timeout=6000)
    except Exception:
        await loc.click(timeout=4000, force=True)
    await asyncio.sleep(0.4)
    await settle(max_wait=6)
    return await snapshot()


@tool("browser_type", "Ввести текст у поле за номером; submit=true натискає Enter.",
      {"ref": {"type": "string"}, "text": {"type": "string"}, "submit": {"type": "boolean"}},
      ["ref", "text"], heavy=True, timeout=30, danger=_danger_type)
async def browser_type(ref: str, text: str, submit: bool = False) -> str:
    loc = await locate(ref.strip("[] "))
    await loc.fill(text, timeout=6000)
    if submit:
        await loc.press("Enter")
        await asyncio.sleep(0.4)
        await settle(max_wait=6)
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


AD_HOSTS = re.compile(r"quickcore|doubleclick|googlesyndication|adservice|adsystem|/ads?/|banner|popads|onclick|adfox|yandex\.ru/ads", re.I)
SKIP_TEXT = re.compile(r"^\s*(пропустити|пропустить|skip)(\s+(рекламу|ad|ads))?\s*[›»>]*\s*$", re.I)
STYLE_FILL_JS = r"""
(el) => {
  el.setAttribute('allow', (el.getAttribute('allow') || '') + '; autoplay; fullscreen');
  Object.assign(el.style, {position: 'fixed', left: '0', top: '0', width: '100vw', height: '100vh',
    zIndex: '2147483647', background: '#000', margin: '0', border: '0', maxWidth: 'none', maxHeight: 'none'});
  document.documentElement.style.overflow = 'hidden';
}
"""
VIDEOS_JS = "() => Array.from(document.querySelectorAll('video')).map(v => ({p: !v.paused && v.currentTime > 0, d: v.duration}))"


def _subtree(fr) -> list:
    out = [fr]
    for c in fr.child_frames:
        out += _subtree(c)
    return out


async def _videos(frames) -> list[dict]:
    vids = []
    for fr in frames:
        try:
            vids += await asyncio.wait_for(fr.evaluate(VIDEOS_JS), 2)
        except Exception:
            continue
    return vids


async def find_player(p):
    """The player: the biggest top-level iframe with a video inside (shadow DOM included,
    because frames are found through Playwright, not querySelector). Full-screen ad overlays are hidden.
    Returns (element handle, frames of the player) or (None, [])."""
    vw, vh = await p.evaluate("[innerWidth, innerHeight]")
    best, best_score, best_frames = None, 0.0, []
    for fr in p.main_frame.child_frames:
        try:
            el = await fr.frame_element()
            box = await el.bounding_box()
        except Exception:
            continue
        if not box or box["width"] < 250 or box["height"] < 140:
            continue
        if AD_HOSTS.search(fr.url or "") or (box["width"] >= 0.95 * vw and box["height"] >= 0.95 * vh and box["x"] <= 2 and box["y"] <= 2):
            try:
                await el.evaluate("(e) => { e.style.display = 'none'; }")  # an ad layer over the page: clicks on it open pop-ups
            except Exception:
                pass
            continue
        frames = _subtree(fr)
        has_video = bool(await _videos(frames))
        score = box["width"] * box["height"] + (1e7 if has_video else 0)
        if score > best_score:
            best, best_score, best_frames = el, score, frames
    return best, best_frames


def describe(vids: list[dict], saw_ad: bool, secs: float) -> str:
    import math

    lens = [v["d"] for v in vids if v["p"] and isinstance(v["d"], (int, float)) and not math.isnan(v["d"])]
    length = ""
    if lens:
        d = max(lens)
        length = ", пряма трансляція" if math.isinf(d) else f", відео {int(d // 3600)} год {int(d % 3600 // 60)} хв"
    ad = f", реклама забрала {int(secs)} с" if saw_ad else ""
    return f"{length}{ad}"


def film_playing(vids: list[dict]) -> bool:
    """A film, not a pre-roll ad: ads are short clips, films are long or live streams."""
    import math

    return any(v["p"] and (v["d"] is None or not isinstance(v["d"], (int, float)) or math.isinf(v["d"])
                           or math.isnan(v["d"]) or v["d"] > 300) for v in vids)


async def _click_skip(frames) -> bool:
    for fr in frames:
        try:
            loc = fr.get_by_text(SKIP_TEXT)
            n = await loc.count()
            for i in range(min(n, 3)):
                item = loc.nth(i)
                if await item.is_visible():
                    await item.click(timeout=2000)
                    return True
        except Exception:
            continue
    return False


async def play_fullscreen(p, settle: float = 2.0, wait_ads: float = 45.0) -> str:
    """Find the player, make it fill the screen, start it, wait out or skip a pre-roll ad."""
    el, frames = None, []
    for _ in range(6):
        el, frames = await find_player(p)
        if el:
            break
        await asyncio.sleep(1.0)
    if el is None:
        # a plain video in the page itself
        try:
            found = await p.evaluate(BIGGEST_PLAYER_JS)
        except Exception:
            found = False
        if not found:
            raise ToolError("на сторінці не знайшов плеєра")
        await p.evaluate(FILL_JS, None)
        frames = [p.main_frame]
    else:
        await el.evaluate(STYLE_FILL_JS)
    await window_state(p, "fullscreen")
    await asyncio.sleep(settle)
    vw = await p.evaluate("[innerWidth, innerHeight]")
    cx, cy = vw[0] / 2, vw[1] / 2
    clicks, saw_ad = 0, False
    t_start = asyncio.get_running_loop().time()
    deadline = t_start + wait_ads
    last_action = 0.0
    while asyncio.get_running_loop().time() < deadline:
        vids = await _videos(frames)
        if film_playing(vids):
            return "грає на весь екран" + describe(vids, saw_ad, asyncio.get_running_loop().time() - t_start)
        ad_playing = any(v["p"] for v in vids)
        saw_ad = saw_ad or ad_playing
        if await _click_skip(frames):
            saw_ad = True
            last_action = asyncio.get_running_loop().time()
            await asyncio.sleep(1.5)
            continue
        now = asyncio.get_running_loop().time()
        # Click only when nothing plays: a click during the ad opens the advertiser's page.
        if not ad_playing and clicks < 3 and now - last_action > 5:
            await p.mouse.click(cx, cy)
            clicks += 1
            last_action = now
        await asyncio.sleep(1.5)
    if film_playing(await _videos(frames)):
        return "грає на весь екран"
    return "плеєр розгорнуто на весь екран, але фільм не пішов (реклама не закінчилась або треба вибрати серію)"


@tool("video_fullscreen", "Розгорнути відео на поточній сторінці браузера Скайнета на весь екран і запустити.",
      {}, [], timeout=45, category="media")
async def video_fullscreen() -> str:
    return await play_fullscreen(await page())


@tool("exit_fullscreen", "Вийти з повного екрана в браузері Скайнета.", {}, [], timeout=10, category="media")
async def exit_fullscreen() -> str:
    p = await page()
    await window_state(p, "maximized")
    return "вийшов з повного екрана"
