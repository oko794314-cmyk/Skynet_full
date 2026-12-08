"""Web search (Perplexity, or Google search through Gemini) and page reading."""
from __future__ import annotations

import html
import re

import httpx

from .base import Context, FREE, ToolError, tool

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
    return await duckduckgo(query)


async def duckduckgo(query: str) -> str:
    """Free search without keys: top results with their snippets."""
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": UA}) as c:
        r = await c.post("https://html.duckduckgo.com/html/", data={"q": query, "kl": "ua-uk"})
    if r.status_code != 200:
        raise ToolError(f"пошук недоступний ({r.status_code})")
    blocks = re.findall(r'(?s)<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</', r.text)
    out = []
    for href, title, snip in blocks[:6]:
        m = re.search(r"uddg=([^&]+)", href)
        from urllib.parse import unquote

        url = unquote(m.group(1)) if m else href
        out.append(f"• {html_to_text(title)}: {html_to_text(snip)} ({url})")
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


@tool("fetch_page", "Прочитати текст вебсторінки за посиланням (без браузера, швидко).",
      {"url": {"type": "string"}}, ["url"], timeout=20)
async def fetch_page(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": UA}) as c:
        r = await c.get(url)
    if r.status_code >= 400:
        raise ToolError(f"сторінка відповіла {r.status_code}")
    text = html_to_text(r.text)
    return text[:6000] + ("\n…(обрізано)" if len(text) > 6000 else "")
