"""Stops the local Qwen server after N minutes without requests, so RAM and VRAM come back on their own.

Started hidden by qwen-start.ps1. Reads llama-server's /metrics (needs --metrics and the API key):
any change in processed tokens, or a request still running, counts as activity.
"""
import argparse
import subprocess
import time
import urllib.request

AI = r"C:\AI"
URL = "http://127.0.0.1:8080/metrics"


def key() -> str:
    try:
        for line in open(rf"{AI}\llama-key.txt", encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    return ""


def snapshot() -> tuple[float, float] | None:
    """(tokens processed so far, requests running now), or None when the server is gone."""
    req = urllib.request.Request(URL, headers={"Authorization": f"Bearer {key()}"})
    try:
        text = urllib.request.urlopen(req, timeout=5).read().decode()
    except OSError:
        return None
    tokens = busy = 0.0
    for line in text.splitlines():
        if line.startswith(("llamacpp:prompt_tokens_total", "llamacpp:tokens_predicted_total")):
            tokens += float(line.split()[-1])
        elif line.startswith("llamacpp:requests_processing"):
            busy = float(line.split()[-1])
    return tokens, busy


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30)
    a = ap.parse_args()
    last, idle_since, misses = None, time.time(), 0
    while True:
        time.sleep(30)
        s = snapshot()
        if s is None:
            misses += 1
            if misses >= 4:  # server stopped by hand or crashed: nothing to watch
                return
            continue
        misses = 0
        if s[1] > 0 or s[0] != last:
            last, idle_since = s[0], time.time()
        elif time.time() - idle_since > a.minutes * 60:
            subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", rf"{AI}\qwen-stop.ps1", "-ModelOnly"],
                           creationflags=0x08000000)  # CREATE_NO_WINDOW
            return


if __name__ == "__main__":
    main()
