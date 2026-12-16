"""Runs real tasks through Skynet's agent on this PC and keeps a short report with screenshots.

    python scripts/pc_trial.py --model local/qwen4-35b --out C:\\AI\\trial "відкрий блокнот і напиши Привіт" ...

For each task: every step with its time, the answer, the last look Skynet took (as JPEG), and a full-screen
screenshot at the end. Approval cards are answered «once» automatically, except send/pay/delete (always «no»),
so a trial can never send, pay or delete anything.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skynet import agent as agent_mod, config  # noqa: E402
from skynet.tools import base, screen  # noqa: E402


async def run(tasks: list[str], model: str, out: Path) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    screen.dpi_aware()
    cfg_over = {"chat_model": model, "task_model": model} if model else {}
    old = {k: config.load()[k] for k in cfg_over}
    config.save(cfg_over)
    report = []
    a = agent_mod.Agent()
    try:
        for n, text in enumerate(tasks, 1):
            events: list[dict] = []
            last_img = None

            async def emit(ev, events=events):
                nonlocal last_img
                events.append({k: v for k, v in ev.items() if k != "image"})
                if ev.get("image"):
                    last_img = ev["image"]
                if ev["type"] == "approve":
                    risky = ev.get("level") == base.ALWAYS
                    asyncio.get_running_loop().call_later(0.2, a.answer, ev["id"], "no" if risky else "once")
                if ev["type"] in ("step_done", "text", "note", "error", "stopped"):
                    print(n, ev["type"], ev.get("tool", ""), str(ev.get("result") or ev.get("text") or "")[:160], flush=True)

            t0 = time.time()
            try:
                await asyncio.wait_for(a.handle(text, emit), 900)
            except asyncio.TimeoutError:
                events.append({"type": "error", "text": "trial timeout 15 min"})
            secs = round(time.time() - t0, 1)
            if last_img:
                (out / f"{n:02d}-look.jpg").write_bytes(base64.b64decode(last_img))
            try:
                data, *_ = screen.grab(max_w=1600, quality=70)  # goes through the same secret mask
                (out / f"{n:02d}-end.jpg").write_bytes(data)
            except Exception as e:  # noqa: BLE001
                print("screenshot failed", e)
            answer = "".join(e.get("text", "") for e in events if e["type"] == "text").strip()
            steps = [e for e in events if e["type"] == "step_done"]
            report.append({"n": n, "task": text, "seconds": secs, "answer": answer[:400],
                           "steps": [(s["tool"], s["ok"], s.get("ms")) for s in steps],
                           "asked": [e["tool"] for e in events if e["type"] == "approve"],
                           "errors": [e.get("text") for e in events if e["type"] == "error"]})
            (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
    finally:
        config.save(old)
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="")
    ap.add_argument("--out", default=str(Path.home() / "skynet-trial"))
    ap.add_argument("tasks", nargs="+")
    args = ap.parse_args()
    rep = asyncio.run(run(args.tasks, args.model, Path(args.out)))
    for r in rep:
        print(f"#{r['n']} {r['seconds']}s steps={len(r['steps'])} asked={r['asked']} :: {r['answer'][:120]}")


if __name__ == "__main__":
    main()
