"""Ready recipes: play a film/series on the person's film site, play YouTube."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import quote_plus, urlparse

from . import browser
from .base import Context, ToolError, tool, section

section(__name__, "media")

LINKS_JS = r"""
(host) => {
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    let u; try { u = new URL(a.href, location.href); } catch (e) { continue; }
    if (!u.hostname.endsWith(host)) continue;
    const r = a.getBoundingClientRect();
    if (r.width < 20 || r.height < 10) continue;
    const img = a.querySelector('img');
    const text = ((a.innerText || '') + ' ' + (a.title || '') + ' ' + (img ? (img.alt || '') : '')).trim().replace(/\s+/g, ' ');
    if (!text) continue;
    out.push({href: u.href, text: text.slice(0, 120), img: !!img, path: u.pathname});
  }
  return out;
}
"""

SEARCH_INPUT_JS = r"""
() => {
  const cands = Array.from(document.querySelectorAll('input[type=search], input[name=story], input[name=q], input[name=s], input[type=text]'));
  for (const el of cands) {
    const r = el.getBoundingClientRect();
    if (r.width > 40 && r.height > 10) { el.setAttribute('data-sky-search', '1'); return true; }
  }
  return false;
}
"""

_word = re.compile(r"[\w']+", re.U)


def words(s: str) -> list[str]:
    return [w for w in _word.findall(s.lower()) if len(w) > 1]


def score(title: str, link: dict) -> float:
    want = words(title)
    if not want:
        return 0
    have = set(words(link["text"]))
    hit = sum(1 for w in want if w in have or any(h.startswith(w[:5]) for h in have if len(w) >= 5))
    s = hit / len(want)
    path = link["path"]
    if re.search(r"/\d+-[^/]+\.html$", path) or re.search(r"\d{2,}", path):
        s += 0.3  # looks like a film page, not a menu item
    if link["img"]:
        s += 0.2
    if any(x in path for x in ("/tags/", "/xfsearch/", "/user/", "/genre", "/year/", "/page/", "/index.php")):
        s -= 0.6
    return s


def pick(title: str, links: list[dict]) -> dict | None:
    best = max(links, key=lambda l: score(title, l), default=None)
    if best and score(title, best) >= 0.6:
        return best
    return None


async def _links(p, host: str) -> list[dict]:
    try:
        return await p.evaluate(LINKS_JS, host)
    except Exception:
        return []


async def find_on_site(site: str, title: str) -> str:
    """URL of the film page on the site, found through the site's own search."""
    u = urlparse(site if "://" in site else "https://" + site)
    host = u.hostname or site
    base = f"{u.scheme}://{u.netloc}"
    p = await browser.goto(base)
    await asyncio.sleep(1.0)
    # 1) the site's own search box
    try:
        if await p.evaluate(SEARCH_INPUT_JS):
            box = p.locator("[data-sky-search]").first
            await box.fill(title, timeout=5000)
            await box.press("Enter")
            await p.wait_for_load_state("domcontentloaded", timeout=15000)
            await asyncio.sleep(1.5)
            hit = pick(title, await _links(p, host))
            if hit:
                return hit["href"]
    except Exception:
        pass
    # 2) the usual DataLife Engine search address
    p = await browser.goto(f"{base}/index.php?do=search&subaction=search&story={quote_plus(title)}")
    await asyncio.sleep(1.0)
    hit = pick(title, await _links(p, host))
    if hit:
        return hit["href"]
    # 3) DuckDuckGo limited to the site
    p = await browser.goto(f"https://html.duckduckgo.com/html/?q={quote_plus('site:' + host + ' ' + title)}")
    try:
        hrefs = await p.evaluate("() => Array.from(document.querySelectorAll('a.result__a')).map(a => a.href)")
    except Exception:
        hrefs = []
    for h in hrefs:
        m = re.search(r"uddg=([^&]+)", h)
        from urllib.parse import unquote

        u = unquote(m.group(1)) if m else h
        if host in u:
            return u
    raise ToolError(f"не знайшов «{title}» на {host}")


@tool("play_film", "Увімкнути фільм або серіал на кіносайті людини (за замовчуванням uaserials.com): знайти, відкрити, запустити й розгорнути на весь екран. Для серіалу можна вказати сезон і серію.",
      {"title": {"type": "string", "description": "назва фільму чи серіалу"},
       "season": {"type": "integer"}, "episode": {"type": "integer"},
       "site": {"type": "string", "description": "інший сайт, якщо людина назвала"}},
      ["title"], timeout=120)
async def play_film(title: str, ctx: Context, season: int = 0, episode: int = 0, site: str = "") -> str:
    site = site or ctx.cfg.get("film_site") or "uaserials.com"
    browser.block_popups = True
    try:
        url = await find_on_site(site, title)
        p = await browser.goto(url)
        await asyncio.sleep(2.0)
        note = ""
        if season or episode:
            note = await choose_episode(p, season, episode)
        status = await browser.play_fullscreen(p)
        return f"{title}: {status}. {note}Сторінка: {url}. Вийти з повного екрана: F11 або «вийди з повного екрана»."
    finally:
        await asyncio.sleep(1.0)
        browser.block_popups = False


EPISODE_JS = r"""
([season, episode]) => {
  const clicked = [];
  const want = (n, words) => (el) => {
    const t = (el.innerText || el.textContent || '').toLowerCase().replace(/\s+/g, ' ').trim();
    return words.some(w => t === w + ' ' + n || t === n + ' ' + w || t === n + ' ' + w + 'а');
  };
  const pickSelect = (n, words) => {
    for (const s of document.querySelectorAll('select')) {
      for (const o of s.options) {
        const t = o.text.toLowerCase();
        if (words.some(w => t.includes(w)) && new RegExp('(^|\\D)' + n + '(\\D|$)').test(t)) {
          s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); return true;
        }
      }
    }
    return false;
  };
  const clickText = (n, words) => {
    for (const el of document.querySelectorAll('li,a,button,div,span')) {
      if (el.children.length > 2) continue;
      if (want(n, words)(el)) { el.click(); return true; }
    }
    return false;
  };
  if (season) { if (pickSelect(season, ['сезон','season']) || clickText(season, ['сезон','season'])) clicked.push('s'); }
  if (episode) { if (pickSelect(episode, ['серія','episode','серия']) || clickText(episode, ['серія','episode','серия'])) clicked.push('e'); }
  return clicked;
}
"""


async def choose_episode(p, season: int, episode: int) -> str:
    done: list[str] = []
    for fr in p.frames:
        try:
            got = await asyncio.wait_for(fr.evaluate(EPISODE_JS, [season, episode]), 4)
            done += got
        except Exception:
            continue
        if done:
            await asyncio.sleep(1.5)
    if season and "s" not in done or episode and "e" not in done:
        return "Сезон/серію сам не знайшов, обери в плеєрі. "
    return f"Сезон {season or '-'}, серія {episode or '-'}. "


@tool("play_youtube", "Знайти і ввімкнути відео на YouTube на весь екран.",
      {"query": {"type": "string"}}, ["query"], timeout=60)
async def play_youtube(query: str) -> str:
    p = await browser.goto(f"https://www.youtube.com/results?search_query={quote_plus(query)}")
    await asyncio.sleep(1.5)
    for label in ("Accept all", "Прийняти все", "Принять все"):
        btn = p.get_by_role("button", name=label)
        try:
            if await btn.count():
                await btn.first.click(timeout=3000)
                await asyncio.sleep(1.5)
                break
        except Exception:
            pass
    link = p.locator("ytd-video-renderer a#video-title").first
    try:
        await link.wait_for(timeout=10000)
        title = (await link.get_attribute("title")) or query
        await link.click()
    except Exception:
        raise ToolError("не знайшов відео на YouTube") from None
    await asyncio.sleep(3.0)
    await browser.window_state(p, "fullscreen")
    try:
        await p.locator("video").first.wait_for(timeout=8000)
        await p.keyboard.press("f")
    except Exception:
        pass
    await asyncio.sleep(1.5)
    playing = await browser.is_playing(p)
    return f"YouTube: «{title}» — " + ("грає на весь екран" if playing else "відкрив, але не бачу, що грає")
