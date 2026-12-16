"""Small auth gateway in front of the local llama-server, for the phone chat (docs/phone-chat).

  phone (GitHub Pages) --HTTPS--> Cloudflare quick tunnel --> 127.0.0.1:8090 (this) --> 127.0.0.1:8080 (llama-server)

- Every request needs "Authorization: Bearer <token>" with the token from C:\\AI\\gateway-token.txt.
- Only GET /health, GET /v1/models and POST /v1/chat/completions are passed on.
- CORS is allowed only for the GitHub Pages origin.
- Rate limits per client: 30 requests a minute; 10 wrong tokens in 10 minutes block that client for 15 minutes.
- If the model was unloaded (idle or stopped), the first request starts it again (about 30 s).
Standard library only. Never commit the token files.
"""
from __future__ import annotations

import collections
import hmac
import http.client
import json
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AI = Path(r"C:\AI")
TOKEN_FILE = AI / "gateway-token.txt"
LLAMA_KEY_FILE = AI / "llama-key.txt"
ORIGINS = {"https://oko794314-cmyk.github.io"}
LISTEN = ("127.0.0.1", 8090)
UPSTREAM = ("127.0.0.1", 8080)
MAX_BODY = 4 * 1024 * 1024
PER_MINUTE = 30
BAD_LIMIT, BAD_WINDOW, BLOCK_FOR = 10, 600, 900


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


class Handler(BaseHTTPRequestHandler):
    server_version = "qwen-gateway"
    sys_version = ""

    def log_message(self, fmt, *args):  # short log, never the token
        sys.stderr.write("%s %s %s\n" % (time.strftime("%H:%M:%S"), self.client(), fmt % args))

    def client(self) -> str:
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def cors(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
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
        ip, now = self.client(), time.time()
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
            return self.reply(200, {"status": "ok", "model": "up" if upstream_up() else "sleeping"})
        self.forward("GET", None)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.reply(404, {"error": "not found"})
        if not self.allowed():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, {"error": "запит завеликий"})
        body = self.rfile.read(n)
        try:
            data = json.loads(body)
        except ValueError:
            return self.reply(400, {"error": "bad json"})
        data["model"] = "qwen4-35b"
        data["max_tokens"] = min(int(data.get("max_tokens") or 2048), 4096)
        self.forward("POST", json.dumps(data).encode())

    def forward(self, method: str, body: bytes | None) -> None:
        if not ensure_model():
            return self.reply(503, {"error": "модель не запустилась на ноуті"})
        headers = {"Authorization": f"Bearer {read_first(LLAMA_KEY_FILE)}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            c = http.client.HTTPConnection(*UPSTREAM, timeout=600)
            c.request(method, self.path, body=body, headers=headers)
            r = c.getresponse()
        except OSError as e:
            return self.reply(502, {"error": f"llama-server: {e}"})
        self.send_response(r.status)
        self.cors()
        self.send_header("Content-Type", r.getheader("Content-Type", "application/json"))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # the phone went away mid-answer
        finally:
            c.close()
        self.close_connection = True


def main() -> None:
    srv = ThreadingHTTPServer(LISTEN, Handler)
    srv.daemon_threads = True
    print(f"qwen-gateway on http://{LISTEN[0]}:{LISTEN[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
