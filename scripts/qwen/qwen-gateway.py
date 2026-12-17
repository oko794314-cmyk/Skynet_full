"""Small auth gateway in front of the local llama-server, for the phone chat (docs/phone-chat).

  phone (GitHub Pages) --HTTPS--> Cloudflare quick tunnel --> 127.0.0.1:8090 (this) --> 127.0.0.1:8080 (llama-server)
                                                                                   \\-> piper.exe (voice, CPU)

- Every request needs "Authorization: Bearer <token>" with the token from C:\\AI\\gateway-token.txt.
- Passed on: GET /health, GET /v1/models, POST /v1/chat/completions (text and photos), POST /v1/audio/speech.
- One queue for the heavy work: an answer of Qwen and a voice-over never run at the same time, so the laptop
  (4 GB GPU) does not lag. Up to 2 people can use it at once; their requests wait their turn in order.
- While a streamed request waits, the phone gets status events: place in the queue, model waking up, started.
- CORS is allowed only for the GitHub Pages origin.
- Rate limits per IP: 30 requests a minute; 10 wrong tokens in 10 minutes block that IP for 15 minutes.
- If the model was unloaded (idle or stopped), the first request starts it again (about 30 s).
Standard library only. Never commit the token files.
"""
from __future__ import annotations

import collections
import hmac
import http.client
import io
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AI = Path(r"C:\AI")
TOKEN_FILE = AI / "gateway-token.txt"
LLAMA_KEY_FILE = AI / "llama-key.txt"
PIPER = AI / "piper" / "piper.exe"
VOICE = AI / "piper" / "uk_UA-ukrainian_tts-medium.onnx"
ORIGINS = {"https://oko794314-cmyk.github.io"}
LISTEN = ("127.0.0.1", 8090)
UPSTREAM = ("127.0.0.1", 8080)
MAX_BODY = 6 * 1024 * 1024          # a photo resized on the phone is ~0.3-1 MB of base64
PER_MINUTE = 30
BAD_LIMIT, BAD_WINDOW, BLOCK_FOR = 10, 600, 900
MAX_CLIENTS = 2                     # people served at once (each by its own device id)
PER_CLIENT_QUEUED = 2               # e.g. one answer + one voice-over of the previous answer
TTS_MAX_CHARS = 2500


def read_first(path: Path) -> str:
    try:
        for line in path.read_text("utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                return line.strip()
    except OSError:
        pass
    return ""


def gateway_token() -> str:
    tok = read_first(TOKEN_FILE)
    if not tok:
        tok = secrets.token_urlsafe(32)
        TOKEN_FILE.write_text(tok + "\n", "utf-8")
    return tok


TOKEN = gateway_token()
_lock = threading.Lock()
_hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)
_bad: dict[str, collections.deque] = collections.defaultdict(collections.deque)
_blocked: dict[str, float] = {}
_start_lock = threading.Lock()


# ---------------------------------------------------------------- queue
class Busy(Exception):
    """The queue is full for this client (or for everyone)."""


class Turns:
    """FIFO: one heavy job (Qwen answer or voice-over) at a time, at most MAX_CLIENTS people in line."""

    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.line: list[tuple[object, str]] = []   # waiting tickets, in order
        self.running: tuple[object, str] | None = None

    def snapshot(self) -> dict:
        with self.cv:
            return {"busy": self.running is not None, "waiting": len(self.line)}

    def join(self, client: str) -> object:
        with self.cv:
            mine = [t for t in self.line if t[1] == client] + ([self.running] if self.running and self.running[1] == client else [])
            people = {t[1] for t in self.line} | ({self.running[1]} if self.running else set())
            if len(mine) >= PER_CLIENT_QUEUED:
                raise Busy("у тебе вже є запит у черзі, дочекайся відповіді")
            if client not in people and len(people) >= MAX_CLIENTS:
                raise Busy("ноут зараз зайнятий двома людьми, спробуй трохи пізніше")
            ticket = (object(), client)
            self.line.append(ticket)
            return ticket

    def wait(self, ticket, on_wait=None) -> None:
        """Blocks until it is this ticket's turn. on_wait(ahead) is called when the place changes and every
        ~10 s (keep-alive); if it raises (the phone went away), the ticket leaves the line."""
        last, last_call = None, 0.0
        try:
            while True:
                with self.cv:
                    if self.running is None and self.line and self.line[0] is ticket:
                        self.line.pop(0)
                        self.running = ticket
                        return
                    ahead = self.line.index(ticket) + (1 if self.running else 0)
                    self.cv.wait(1.0)
                now = time.time()
                if on_wait and (ahead != last or now - last_call > 10):
                    on_wait(ahead)
                    last, last_call = ahead, now
        except BaseException:
            with self.cv:
                if ticket in self.line:
                    self.line.remove(ticket)
                self.cv.notify_all()
            raise

    def done(self, ticket) -> None:
        with self.cv:
            if self.running is ticket:
                self.running = None
            elif ticket in self.line:
                self.line.remove(ticket)
            self.cv.notify_all()


TURNS = Turns()


# ---------------------------------------------------------------- model
def upstream_up() -> bool:
    try:
        c = http.client.HTTPConnection(*UPSTREAM, timeout=3)
        c.request("GET", "/health")
        ok = c.getresponse().status == 200
        c.close()
        return ok
    except OSError:
        return False


def ensure_model() -> bool:
    if upstream_up():
        return True
    with _start_lock:  # one start at a time, others wait for it
        if upstream_up():
            return True
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(AI / "qwen-start.ps1")],
                       creationflags=0x08000000, timeout=240)
        return upstream_up()


# ---------------------------------------------------------------- voice
VOICES = {"lada": 0, "mykyta": 1, "tetiana": 2}


def tts_ready() -> bool:
    return PIPER.exists() and VOICE.exists()


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def speakable(text: str) -> str:
    """Markdown answer -> plain text worth reading aloud."""
    t = re.sub(r"```.*?(```|$)", " (код пропускаю) ", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", " посилання ", t)
    t = re.sub(r"^\s{0,3}(#{1,6}|[-*+]|\d+[.)])\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~|>#]+", " ", t)
    t = _EMOJI.sub("", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t).strip()
    return t[:TTS_MAX_CHARS]


def synth(text: str, voice: str, speed: float) -> bytes:
    """Piper on the CPU at below-normal priority -> WAV bytes (22.05 kHz mono)."""
    rate = 22050
    try:
        rate = json.loads(Path(str(VOICE) + ".json").read_text("utf-8"))["audio"]["sample_rate"]
    except (OSError, ValueError, KeyError):
        pass
    args = [str(PIPER), "--model", str(VOICE), "--speaker", str(VOICES.get(voice, 1)),
            "--length_scale", f"{1 / max(0.7, min(speed, 1.5)):.2f}", "--sentence_silence", "0.25", "--output-raw"]
    p = subprocess.run(args, input=text.replace("\n", " ").encode("utf-8"), capture_output=True,
                       creationflags=0x08000000 | 0x00004000, timeout=180, cwd=str(PIPER.parent))
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError((p.stderr or b"").decode("utf-8", "replace")[-300:] or "piper failed")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(p.stdout)
    return buf.getvalue()


def has_image(data: dict) -> bool:
    for m in data.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in c):
            return True
    return False


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "qwen-gateway"
    sys_version = ""

    def log_message(self, fmt, *args):  # short log, never the token
        sys.stderr.write("%s %s %s\n" % (time.strftime("%H:%M:%S"), self.ip(), fmt % args))

    def ip(self) -> str:
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def client(self) -> str:
        """One person = one device: the phone sends a random X-Client-Id (two phones on one Wi-Fi share an IP)."""
        cid = re.sub(r"[^A-Za-z0-9_-]", "", self.headers.get("X-Client-Id", ""))[:40]
        return self.ip() + "/" + cid

    def cors(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Client-Id")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")

    def reply(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self) -> bool:
        """Origin, rate limit and token. Sends the error itself when not allowed."""
        origin = self.headers.get("Origin")
        if origin and origin not in ORIGINS:
            self.reply(403, {"error": "origin not allowed"})
            return False
        ip, now = self.ip(), time.time()
        with _lock:
            if _blocked.get(ip, 0) > now:
                self.reply(429, {"error": "заблоковано на 15 хв через неправильний токен"})
                return False
            hits = _hits[ip]
            while hits and hits[0] < now - 60:
                hits.popleft()
            if len(hits) >= PER_MINUTE:
                self.reply(429, {"error": "забагато запитів, зачекай хвилину"})
                return False
            hits.append(now)
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {TOKEN}".encode()):
            with _lock:
                bad = _bad[ip]
                while bad and bad[0] < now - BAD_WINDOW:
                    bad.popleft()
                bad.append(now)
                if len(bad) >= BAD_LIMIT:
                    _blocked[ip] = now + BLOCK_FOR
            self.reply(401, {"error": "неправильний токен"})
            return False
        return True

    def read_json(self) -> dict | None:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            self.reply(413, {"error": "запит завеликий"})
            return None
        try:
            data = json.loads(self.rfile.read(n))
        except ValueError:
            self.reply(400, {"error": "bad json"})
            return None
        if not isinstance(data, dict):
            self.reply(400, {"error": "bad json"})
            return None
        return data

    # --- SSE helpers (used once the gateway has taken over a streamed answer)
    def sse_open(self) -> None:
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def sse(self, obj: dict) -> None:
        self.wfile.write(b"data: " + json.dumps(obj, ensure_ascii=False).encode() + b"\n\n")
        self.wfile.flush()

    def status(self, state: str, **extra) -> None:
        self.sse({"skynet": dict(state=state, **extra)})

    def do_OPTIONS(self):
        self.send_response(204 if self.headers.get("Origin", "") in ORIGINS else 403)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path not in ("/health", "/v1/models"):
            return self.reply(404, {"error": "not found"})
        if not self.allowed():
            return
        if self.path == "/health":
            return self.reply(200, {"status": "ok", "model": "up" if upstream_up() else "sleeping",
                                    "queue": TURNS.snapshot(), "tts": tts_ready(), "voices": list(VOICES)})
        if not ensure_model():
            return self.reply(503, {"error": "модель не запустилась на ноуті"})
        self.proxy("GET", None, stream_to_client=False)

    def do_POST(self):
        if self.path not in ("/v1/chat/completions", "/v1/audio/speech"):
            return self.reply(404, {"error": "not found"})
        if not self.allowed():
            return
        data = self.read_json()
        if data is None:
            return
        if self.path == "/v1/audio/speech":
            return self.speech(data)
        data["model"] = "qwen4-35b"
        data["max_tokens"] = min(int(data.get("max_tokens") or 2048), 4096)
        if data.get("stream"):
            data["return_progress"] = True   # llama-server reports prompt (and photo) processing progress
            return self.chat_stream(data)
        self.chat_plain(data)

    # --- chat, not streamed (used by the phone for context compaction): waits its turn silently
    def chat_plain(self, data: dict) -> None:
        try:
            ticket = TURNS.join(self.client())
        except Busy as e:
            return self.reply(429, {"error": str(e)})
        try:
            TURNS.wait(ticket)
            if not ensure_model():
                return self.reply(503, {"error": "модель не запустилась на ноуті"})
            self.proxy("POST", json.dumps(data).encode(), stream_to_client=False)
        finally:
            TURNS.done(ticket)

    # --- chat, streamed: status events while waiting, then the model's own SSE
    def chat_stream(self, data: dict) -> None:
        try:
            ticket = TURNS.join(self.client())
        except Busy as e:
            return self.reply(429, {"error": str(e)})
        try:
            self.sse_open()
            TURNS.wait(ticket, on_wait=lambda ahead: self.status("queue", ahead=ahead))
            if not upstream_up():
                self.status("waking")
                if not ensure_model():
                    return self.sse({"error": {"message": "модель не запустилась на ноуті"}})
            self.status("started", image=has_image(data))
            self.proxy("POST", json.dumps(data).encode(), stream_to_client=True)
        except OSError:
            pass  # the phone went away
        finally:
            TURNS.done(ticket)
        self.close_connection = True

    def proxy(self, method: str, body: bytes | None, stream_to_client: bool) -> None:
        """Sends the request to llama-server. stream_to_client: the SSE head was already sent, pass the body
        on (errors become an SSE error event); otherwise copy status and body as they are."""
        headers = {"Authorization": f"Bearer {read_first(LLAMA_KEY_FILE)}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            c = http.client.HTTPConnection(*UPSTREAM, timeout=600)
            c.request(method, self.path, body=body, headers=headers)
            r = c.getresponse()
        except OSError as e:
            if stream_to_client:
                return self.sse({"error": {"message": f"llama-server: {e}"}})
            return self.reply(502, {"error": f"llama-server: {e}"})
        try:
            if stream_to_client:
                if r.status != 200:
                    raw = r.read().decode("utf-8", "replace")
                    try:
                        msg = json.loads(raw).get("error", raw)
                        msg = msg.get("message", msg) if isinstance(msg, dict) else msg
                    except ValueError:
                        msg = raw
                    return self.sse({"error": {"message": str(msg)[:500], "status": r.status}})
            else:
                self.send_response(r.status)
                self.cors()
                self.send_header("Content-Type", r.getheader("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # the phone went away mid-answer; closing upstream stops the generation
        finally:
            c.close()
        self.close_connection = True

    # --- voice-over: same queue, CPU only, returns audio/wav
    def speech(self, data: dict) -> None:
        if not tts_ready():
            return self.reply(503, {"error": "озвучка не встановлена на ноуті (C:\\AI\\piper)"})
        text = speakable(str(data.get("input") or ""))
        if not text:
            return self.reply(400, {"error": "нема що озвучувати"})
        try:
            speed = float(data.get("speed") or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        try:
            ticket = TURNS.join(self.client())
        except Busy as e:
            return self.reply(429, {"error": str(e)})
        try:
            TURNS.wait(ticket)
            t0 = time.time()
            audio = synth(text, str(data.get("voice") or "mykyta"), speed)
            took = time.time() - t0
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            return self.reply(500, {"error": f"озвучка: {e}"})
        finally:
            TURNS.done(ticket)
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(audio)))
        self.send_header("X-Synth-Seconds", f"{took:.2f}")
        self.send_header("Access-Control-Expose-Headers", "X-Synth-Seconds")
        self.end_headers()
        self.wfile.write(audio)


def main() -> None:
    srv = ThreadingHTTPServer(LISTEN, Handler)
    srv.daemon_threads = True
    print(f"qwen-gateway on http://{LISTEN[0]}:{LISTEN[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
