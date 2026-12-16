"""python -m skynet  → starts the server and opens Skynet Lab in an app window."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

PORT = 8777


def open_window(url: str) -> None:
    """Open the Lab as a clean app window (Edge/Chrome --app), else in the normal browser."""
    candidates = []
    if sys.platform == "win32":
        pf = [os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")]
        for base in pf:
            if base:
                candidates += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                               os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    else:
        candidates += [shutil.which(x) or "" for x in ("google-chrome", "chromium", "microsoft-edge")]
    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1100,800"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def main() -> None:
    ap = argparse.ArgumentParser(prog="skynet")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--catalog", action="store_true", help="надрукувати каталог інструментів (Markdown)")
    ap.add_argument("--doctor", action="store_true", help="перевірити всі безпечні інструменти на цьому ПК")
    a = ap.parse_args()
    if a.catalog:
        from . import agent  # noqa: F401  registers every tool
        from . import catalog

        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        print(catalog.markdown())
        return
    if a.doctor:
        from . import doctor

        sys.exit(doctor.main())
    import uvicorn

    from .tools.screen import dpi_aware

    dpi_aware()

    url = f"http://127.0.0.1:{a.port}/"
    if not a.no_window:
        threading.Thread(target=lambda: (time.sleep(1.5), open_window(url)), daemon=True).start()
    print(f"Скайнет Лаб: {url}")
    uvicorn.run("skynet.server:app", host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
