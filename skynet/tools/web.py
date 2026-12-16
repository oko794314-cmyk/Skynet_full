"""Web search (Perplexity, or Google search through Gemini) and page reading."""
from __future__ import annotations

import html
import re

import httpx

from .base import Context, FREE, ToolError, tool, section

section(__name__, "web")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"


async def perplexity(key: str, query: str) -> str:
    async with httpx.AsyncClient(timeout=25) as c:
        r = await c.post(
            "https://api.perplexity.ai/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "sonar", "messages": [
                {"role": "system", "content": "Відповідай коротко, українською, з фактами."},
                {"role": "user", "content": query}]},
        )
    if r.status_code != 200:
        raise ToolError(f"Perplexity відповів {r.status_code}: {r.text[:200]}")
    data = r.json()
    text = data["choices"][0]["message"]["content"]
    cites = data.get("citations") or [s.get("url") for s in data.get("search_results", []) if s.get("url")]
    if cites:
        text += "\n\nДжерела:\n" + "\n".join(f"[{i + 1}] {u}" for i, u in enumerate(cites[:6]))
    return text


@tool("web_search", "Пошук в інтернеті: свіжі факти, новини, ціни, розклади. Повертає коротку відповідь з джерелами.",
      {"query": {"type": "string"}}, ["query"], timeout=30)
async def web_search(query: str, ctx: Context) -> str:
    key = ctx.cfg.get("perplexity_key")
    if key:
        try:
            return await perplexity(key, query)
        except (ToolError, httpx.HTTPError):
            pass  # fall back to Google through Gemini
    from .. import llm

    if ctx.cfg.get("gemini_key"):
        try:
            return await llm.grounded_search(ctx.cfg, query)
        except ToolError:
            pass  # free Google-search quota runs out fast: fall back to DuckDuckGo
    snippets = ""
    for engine in (duckduckgo, bing, wikipedia):
        try:
            snippets = await engine(query)
            break
        except (ToolError, httpx.HTTPError, ValueError):
            continue
    if not snippets:
        raise ToolError("пошук зараз недоступний: пошуковики не відповіли або не дали відповідних результатів")
    return snippets + await read_top(snippets, query)


async def read_top(snippets: str, query: str, limit: int = 1500) -> str:
    """Snippets rarely hold the number itself: read the first result page and keep the lines that matter."""
    urls = re.findall(r"\((https?://[^)\s]+)\)", snippets)
    words = [w for w in re.findall(r"\w{4,}", query.lower())]
    for url in urls[:2]:
        try:
            text = await fetch_page(url)
        except Exception:
            continue
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        keep = [ln for ln in lines if any(w[:5] in ln.lower() for w in words) and re.search(r"\d", ln)][:15]
        if keep:
            return f"\n\nЗі сторінки {url}:\n" + "\n".join(keep)[:limit]
    return ""


def relevant(query: str, results: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Keep results that share a word stem with the query: a scraped page sometimes ignores the query
    and returns generic links (seen on Svat's PC: Bing answered «столиця України» with Chrome pages)."""
    stems = {w[:5] for w in re.findall(r"\w{3,}", query.lower())}
    if not stems:
        return results
    return [r for r in results if any(st in (r[1] + " " + r[2] + " " + r[0]).lower() for st in stems)]


def bing_url(u: str) -> str:
    """Bing wraps links in bing.com/ck/a?…&u=a1<base64>: unwrap to the real address."""
    import base64
    from urllib.parse import parse_qs, urlparse

    u = html.unescape(html.unescape(u))
    if "bing.com/ck/a" in u:
        q = parse_qs(urlparse(u).query).get("u", [""])[0]
        if q.startswith("a1"):
            try:
                b = q[2:]
                return base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8")
            except Exception:  # noqa: BLE001
                pass
    return u


async def bing(query: str) -> str:
    from urllib.parse import quote_plus

    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": UA, "Accept-Language": "uk,en;q=0.8"}) as c:
        r = await c.get(f"https://www.bing.com/search?q={quote_plus(query)}&setlang=uk&cc=UA&form=QBLH")
    blocks = re.findall(r'(?s)<li class="b_algo".*?<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?<p[^>]*>(.*?)</p>', r.text)
    found = relevant(query, [(bing_url(u), html_to_text(t), html_to_text(sn)) for u, t, sn in blocks])
    if not found:
        raise ToolError("Bing не дав відповідних результатів")
    return "Результати пошуку (Bing):\n" + "\n".join(f"• {t}: {sn} ({u})" for u, t, sn in found[:6])


async def wikipedia(query: str) -> str:
    """Last free fallback for facts: Ukrainian Wikipedia's own search API."""
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "SkynetAssistant/0.1"}) as c:
        r = await c.get("https://uk.wikipedia.org/w/api.php", params={
            "action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 5, "utf8": 1})
    hits = (r.json().get("query") or {}).get("search") or [] if r.status_code == 200 else []
    if not hits:
        raise ToolError("пошук нічого не дав")
    from urllib.parse import quote

    return "Результати пошуку (Вікіпедія):\n" + "\n".join(
        f"• {h['title']}: {html_to_text(h.get('snippet', ''))} (https://uk.wikipedia.org/wiki/{quote(h['title'].replace(' ', '_'))})"
        for h in hits)


async def duckduckgo(query: str) -> str:
    """Free search without keys: top results with their snippets."""
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": UA}) as c:
        r = await c.post("https://html.duckduckgo.com/html/", data={"q": query, "kl": "ua-uk"})
    if r.status_code != 200:  # 202 = DuckDuckGo's bot check
        raise ToolError(f"пошук недоступний ({r.status_code})")
    blocks = re.findall(r'(?s)<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</', r.text)
    out = []
    for href, title, snip in blocks[:6]:
        m = re.search(r"uddg=([^&]+)", href)
        from urllib.parse import unquote

        url = unquote(m.group(1)) if m else href
        out.append(f"• {html_to_text(title)}: {html_to_text(snip)} ({url})")
    out = [o for o in out if relevant(query, [(o, "", "")])]
    if not out:
        raise ToolError("пошук нічого не дав")
    return "Результати пошуку (DuckDuckGo):\n" + "\n".join(out)


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
    return re.sub(r"\n\s*\n+", "\n", raw).strip()


MAX_PAGE_BYTES = 8_000_000


@tool("fetch_page", "Прочитати текст сторінки самому, без браузера (людина її не побачить). Вміє й PDF. «Відкрий сайт» = browser_open.",
      {"url": {"type": "string"}}, ["url"], timeout=25)
async def fetch_page(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": UA}) as c:
        try:
            async with c.stream("GET", url) as r:
                if r.status_code >= 400:
                    raise ToolError(f"сторінка відповіла {r.status_code}")
                ctype = r.headers.get("content-type", "").lower()
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_PAGE_BYTES:
                        break
                enc = r.encoding or "utf-8"
        except httpx.ConnectError:
            raise ToolError(f"не можу підключитись до {url}") from None
        except httpx.TimeoutException:
            raise ToolError("сайт не відповів вчасно") from None
        except httpx.HTTPError as e:
            raise ToolError(f"не вдалось відкрити сторінку: {type(e).__name__}") from None
    if "pdf" in ctype or body[:5] == b"%PDF-":
        import io

        try:
            from pypdf import PdfReader
        except ImportError:
            raise ToolError("для PDF потрібен пакет pypdf (запусти update.bat)") from None
        text = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(body)).pages[:30])
    elif ctype and not any(x in ctype for x in ("html", "text", "json", "xml")):
        raise ToolError(f"це не сторінка, а файл ({ctype.split(';')[0]}); щоб зберегти, download_file")
    else:
        raw = body.decode(enc, errors="replace")
        text = html_to_text(raw) if ("html" in ctype or "<html" in raw[:2000].lower()) else raw
    text = text.strip()
    if not text:
        return "сторінка порожня (можливо, її малює JavaScript: спробуй browser_open)"
    return text[:6000] + ("\n…(обрізано)" if len(text) > 6000 else "")
