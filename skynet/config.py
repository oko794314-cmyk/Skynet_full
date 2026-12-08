"""Settings and data folder.

Everything lives in one folder: %APPDATA%/Skynet on Windows, ~/.skynet elsewhere
(override with SKYNET_HOME). Keys are kept only in config.json there.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "gemini_key": "",
    "perplexity_key": "",
    "coarena_key": "",
    "coarena_base": "https://coarena.ai/api/v1",
    # Fast model for chat and one-step actions, stronger one for multi-step tasks.
    # A name like "coarena/claude-haiku-5-5" uses Coarena instead of Google.
    # Measured on Svat's PC (2026-12-08, «привіт» with all tools): 3.5-flash-lite minimal 0.7 s,
    # 3.1-flash-lite low 0.9 s; 3.5-flash-lite on low 11.9 s, 3.5-flash 53 s.
    "chat_model": "gemini-3.5-flash-lite",
    "chat_thinking": "minimal",
    "task_model": "gemini-3.1-flash-lite",
    "task_thinking": "low",
    "film_site": "uaserials.com",
    "max_steps": 15,
    "model_timeout": 40,
    "browser_channel": "chrome",  # chrome | msedge | chromium
    "documents_dir": "",  # empty = ~/Documents/Skynet
}

_lock = threading.Lock()


def home() -> Path:
    env = os.environ.get("SKYNET_HOME")
    if env:
        p = Path(env)
    elif os.name == "nt" and os.environ.get("APPDATA"):
        p = Path(os.environ["APPDATA"]) / "Skynet"
    else:
        p = Path.home() / ".skynet"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _path() -> Path:
    return home() / "config.json"


def load() -> dict[str, Any]:
    data = dict(DEFAULTS)
    p = _path()
    if p.exists():
        try:
            data.update(json.loads(p.read_text("utf-8")))
        except (OSError, ValueError):
            pass
    if not data["gemini_key"]:
        data["gemini_key"] = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    if not data["coarena_key"]:
        data["coarena_key"] = os.environ.get("COARENA_API_KEY", "")
    if not data["perplexity_key"]:
        data["perplexity_key"] = os.environ.get("PERPLEXITY_API_KEY", "")
    return data


def save(changes: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        p = _path()
        current: dict[str, Any] = {}
        if p.exists():
            try:
                current = json.loads(p.read_text("utf-8"))
            except (OSError, ValueError):
                current = {}
        for k, v in changes.items():
            if k in DEFAULTS:
                current[k] = v
        p.write_text(json.dumps(current, ensure_ascii=False, indent=2), "utf-8")
    return load()


def public(cfg: dict[str, Any]) -> dict[str, Any]:
    """Settings safe to show in the UI: keys are masked."""
    out = dict(cfg)
    for k in ("gemini_key", "perplexity_key", "coarena_key"):
        v = out.get(k) or ""
        out[k] = ("…" + v[-4:]) if v else ""
    return out


def documents_dir(cfg: dict[str, Any] | None = None) -> Path:
    cfg = cfg or load()
    d = Path(cfg["documents_dir"]) if cfg.get("documents_dir") else Path.home() / "Documents" / "Skynet"
    d.mkdir(parents=True, exist_ok=True)
    return d
