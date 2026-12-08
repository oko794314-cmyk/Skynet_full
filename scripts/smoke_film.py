"""Dev check: the film recipe on a local fake film site (search → page → player → full screen → playing).

Run: python scripts/smoke_film.py  (needs a display; on Linux use xvfb-run)
"""
import asyncio
import os
import sys
import tempfile

os.environ.setdefault("SKYNET_HOME", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skynet import config  # noqa: E402
from skynet.tools import base, browser, media  # noqa: E402


async def main(site: str) -> None:
    cfg = config.save({"browser_channel": "chromium"})
    ctx = base.Context(cfg=cfg)
    out = await base.run(base.REGISTRY["play_film"], {"title": "Дюна", "site": site}, ctx)
    print("RESULT:", out)
    p = await browser.page()
    print("URL:", p.url, "pages:", len(p.context.pages))
    shot = os.environ.get("SHOT")
    if shot:
        await p.screenshot(path=shot)
    assert "грає на весь екран" in out, out
    assert len(p.context.pages) == 1, "popup was not closed"


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8099"))
