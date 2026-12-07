#!/usr/bin/env python3
"""lilchat server: serves the UI and relays everything the UI needs.

The page only ever talks to its own origin (this server). Upstream URLs and
API keys live in settings.json and are added here, server-side, so they never
travel to the browser.

Routes
    GET  /                          chat.html
    GET  /fetch?url=…               page text (readability-lite)
    GET  /search?q=…                SearXNG relay
    POST /v1/…                      local OpenAI-compatible model relay
    POST /proxy/anthropic/v1/messages      Claude relay, key added here
    POST /proxy/openai/v1/chat/completions OpenAI relay, key added here
    GET  /api/status                one-shot reachability check
    GET  /api/settings              settings (keys reported as set/unset)
    PUT  /api/settings              partial update
    GET  /api/chats                 chat index
    GET  /api/chats/<id>            one chat
    PUT  /api/chats/<id>            create or overwrite one chat
    DELETE /api/chats/<id>          delete one chat
    GET  /api/export                every chat, in the export format

Run standalone for development:  python3 proxy.py
"""

from __future__ import annotations

import copy
import html
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import store

PORT = 8889
HERE = os.path.dirname(os.path.abspath(__file__))

# Any write carries this header. Cross-origin JS cannot add a custom header
# without a CORS preflight, and preflights are never answered here.
WRITE_HEADER = "X-Lilchat"

MAX_BODY = 32 * 1024 * 1024          # a chat with very long pastes still fits
CHUNK = 1024                          # stream granularity (same as before)

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


def resource_path(name: str) -> str:
    """chat.html lives next to the sources in development and in the
    PyInstaller bundle (sys._MEIPASS) once packaged."""
    base = getattr(sys, "_MEIPASS", HERE)
    return os.path.join(base, name)


CHAT_HTML = resource_path("chat.html")


# ── network helpers ──────────────────────────────────────────────────────
_ips_cache: tuple[float, set[str]] = (0.0, set())


def lan_ip() -> str | None:
    """Best-effort LAN address. No packets are sent (UDP connect only sets
    the route's source address)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def local_names() -> set[str]:
    """Host header values that mean 'this machine'."""
    global _ips_cache
    now = time.time()
    if now - _ips_cache[0] < 60 and _ips_cache[1]:
        return _ips_cache[1]

    names = {"localhost", "127.0.0.1", "::1"}
    ip = lan_ip()
    if ip:
        names.add(ip)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            names.add(info[4][0])
    except OSError:
        pass
    host = socket.gethostname().lower()
    if host:
        names.add(host)
        names.add(host + ".local")
    _ips_cache = (now, names)
    return names


def host_of(url: str) -> tuple[str, int]:
    u = urllib.parse.urlsplit(url if "//" in url else "//" + url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return (u.hostname or "localhost"), port


def port_open(url: str, timeout: float = 0.5) -> bool:
    if not url:
        return False
    try:
        host, port = host_of(url)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "lilchat"

    # ── plumbing ─────────────────────────────────────────────────────────
    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", extra_headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers:
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status, obj, extra_headers=()):
        self._send(status, json.dumps(obj), "application/json; charset=utf-8", extra_headers)

    def _err(self, status, msg):
        self._json(status, {"error": msg})

    def _body(self) -> bytes:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return b""
        if n > MAX_BODY:
            raise ValueError("request body too large")
        return self.rfile.read(n)

    def _json_body(self):
        """Body bytes, or None after answering 413 (keeping the socket sane)."""
        try:
            return self._body()
        except ValueError:
            self.close_connection = True
            self._err(413, "request body too large")
            return None

    def _is_local(self) -> bool:
        return (self.client_address[0] or "") in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        try:
            name = urllib.parse.urlsplit("//" + host).hostname or ""
        except ValueError:
            return False
        return name in local_names()

    def _same_origin(self) -> bool:
        # Sec-Fetch-Site is set by every current browser; 'none' means a
        # direct navigation (address bar, curl, WKWebView first load).
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if site and site not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin")
        if origin and origin != "null":
            o = urllib.parse.urlsplit(origin)
            if (o.netloc or "").lower() != (self.headers.get("Host") or "").lower():
                return False
        return True

    def _guard(self) -> bool:
        """Reject foreign Host headers (DNS rebinding) and foreign origins."""
        if not self._host_ok():
            self.close_connection = True   # don't parse an unread body as a new request
            self._err(403, "forbidden host")
            return False
        if not self._same_origin():
            self.close_connection = True
            self._err(403, "cross-origin request refused")
            return False
        return True

    def _guard_write(self) -> bool:
        if not self._guard():
            return False
        if self.headers.get(WRITE_HEADER) != "1":
            self.close_connection = True
            self._err(403, f"missing {WRITE_HEADER} header")
            return False
        return True

    # ── routing ──────────────────────────────────────────────────────────
    def do_OPTIONS(self):
        # No CORS preflight is answered on purpose: nothing outside this
        # origin should be driving the API.
        self._send(204, b"")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/chat.html"):
            if not self._host_ok():
                return self._err(403, "forbidden host")
            return self.serve_chat()

        if not self._guard():
            return

        if path == "/fetch":
            return self.fetch_url(parsed)
        if path == "/search":
            return self.search(parsed)
        if path.startswith("/v1/"):
            return self.relay(settings_llm_url(), parsed, "GET")

        if path == "/api/status":
            return self.api_status()
        if path == "/api/settings":
            return self.get_settings()
        if path == "/api/chats":
            return self.list_chats()
        if path.startswith("/api/chats/"):
            return self.get_chat(path[len("/api/chats/"):])
        if path == "/api/export":
            return self.export_chats()

        self._err(404, "not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return

        if parsed.path.startswith("/v1/"):
            return self.relay(settings_llm_url(), parsed, "POST")
        if parsed.path == "/proxy/anthropic/v1/messages":
            return self.relay_anthropic(parsed)
        if parsed.path == "/proxy/openai/v1/chat/completions":
            return self.relay_openai(parsed)
        self._err(404, "not found")

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return
        if parsed.path == "/api/settings":
            return self.put_settings()
        if parsed.path.startswith("/api/chats/"):
            return self.put_chat(parsed.path[len("/api/chats/"):])
        self._err(404, "not found")

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return
        if parsed.path.startswith("/api/chats/"):
            cid = parsed.path[len("/api/chats/"):]
            if not store.valid_id(cid):
                return self._err(400, "invalid chat id")
            store.delete_chat(cid)
            return self._json(200, {"ok": True})
        self._err(404, "not found")

    # ── static UI ────────────────────────────────────────────────────────
    def serve_chat(self):
        try:
            with open(CHAT_HTML, "rb") as f:
                body = f.read()
        except OSError as e:
            return self._send(500, f"Could not read {CHAT_HTML}: {e}")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ── web helpers ──────────────────────────────────────────────────────
    def fetch_url(self, parsed):
        target = urllib.parse.parse_qs(parsed.query).get("url", [None])[0]
        if not target:
            return self._err(400, "missing url")
        try:
            req = urllib.request.Request(target, headers=BROWSER_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode("utf-8", errors="ignore")
            for tag in ("script", "style", "nav", "footer", "header"):
                raw = re.sub(rf"<{tag}[\s\S]*?</{tag}>", "", raw, flags=re.I)
            raw = re.sub(r"<[^>]+>", " ", raw)
            text = re.sub(r"\s+", " ", html.unescape(raw)).strip()[:6000]
            self._send(200, text)
        except Exception as e:
            self._send(502, f"Fetch failed: {e}")

    def search(self, parsed):
        base = store.load_settings().get("searxngUrl", "")
        if not base:
            return self._err(503, "SearXNG is not configured (Settings → Search).")
        try:
            with urllib.request.urlopen(base + self.path, timeout=15) as r:
                self._send(200, r.read(), "application/json")
        except Exception:
            self._err(502, "SearXNG not reachable. Is it running?")

    # ── upstream relays ──────────────────────────────────────────────────
    def _relay_response(self, resp):
        self.send_response(resp.status)
        for k, v in resp.headers.items():
            if k.lower() in ("transfer-encoding", "connection", "content-length",
                             "keep-alive", "access-control-allow-origin",
                             "server", "date"):
                continue
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.close_connection = True
        self.end_headers()
        # Small chunks + flush: tokens appear as the model produces them.
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            try:
                self.wfile.write(chunk)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                break   # the user stopped generating or closed the window

    def _upstream(self, url, method, body, headers):
        req = urllib.request.Request(url, data=body, method=method)
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            return urllib.request.urlopen(req, timeout=600), None
        except urllib.error.HTTPError as e:
            # pass the provider's own error body through unchanged
            return None, (e.code, e.read() or str(e).encode(),
                          e.headers.get("Content-Type", "application/json"))
        except Exception as e:
            return None, (502, json.dumps({"error": f"Upstream unreachable: {e}"}).encode(),
                          "application/json")

    def relay(self, base, parsed, method):
        """OpenAI-compatible local model server (`/v1/...`)."""
        if not base:
            return self._err(400, "No LLM server URL set (Settings → Providers).")
        url = base + parsed.path + (("?" + parsed.query) if parsed.query else "")
        try:
            body = self._body() if method != "GET" else None
        except ValueError as e:
            return self._err(413, str(e))
        headers = {}
        for h in ("Content-Type", "Accept", "Authorization"):
            if self.headers.get(h):
                headers[h] = self.headers[h]
        headers.setdefault("Content-Type", "application/json")

        resp, err = self._upstream(url, method, body, headers)
        if err:
            code, payload, ctype = err
            if code == 502:
                payload = json.dumps({"error": f"LLM unreachable at {base}"}).encode()
            return self._send(code, payload, ctype)
        with resp:
            self._relay_response(resp)

    def relay_anthropic(self, parsed):
        s = store.load_settings()
        key = s["apiKeys"].get("claude", "")
        if not key:
            return self._err(400, "No Claude API key saved. Add one in Settings.")
        try:
            body = self._body()
        except ValueError as e:
            return self._err(413, str(e))
        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": self.headers.get("anthropic-version") or "2023-06-01",
            "Accept": "text/event-stream",
        }
        resp, err = self._upstream("https://api.anthropic.com" + parsed.path, "POST", body, headers)
        if err:
            code, payload, ctype = err
            return self._send(code, payload, ctype)
        with resp:
            self._relay_response(resp)

    def relay_openai(self, parsed):
        s = store.load_settings()
        key = s["apiKeys"].get("openai", "")
        if not key:
            return self._err(400, "No OpenAI API key saved. Add one in Settings.")
        try:
            body = self._body()
        except ValueError as e:
            return self._err(413, str(e))
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
        resp, err = self._upstream("https://api.openai.com" + parsed.path, "POST", body, headers)
        if err:
            code, payload, ctype = err
            return self._send(code, payload, ctype)
        with resp:
            self._relay_response(resp)

    # ── API: settings ────────────────────────────────────────────────────
    def api_status(self):
        s = store.load_settings()
        self._json(200, {
            "llm": port_open(s.get("llmBaseUrl", "")),
            "searxng": port_open(s.get("searxngUrl", "")),
            "llmUrl": s.get("llmBaseUrl", ""),
            "searxngUrl": s.get("searxngUrl", ""),
            "searxngConfigured": bool(s.get("searxngUrl")),
        })

    def get_settings(self):
        self._json(200, public_settings(store.load_settings(), self._is_local()))

    def put_settings(self):
        raw = self._json_body()
        if raw is None:
            return
        try:
            patch = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        if not isinstance(patch, dict):
            return self._err(400, "expected a JSON object")

        cur = store.load_settings()
        was_lan = bool(cur.get("lanAccess"))

        for field in ("llmBaseUrl", "searxngUrl"):
            if field in patch:
                try:
                    cur[field] = clean_url(patch[field], field)
                except ValueError as e:
                    return self._err(400, str(e))

        for field in ("lanAccess", "autoStartSearxng"):
            if field in patch:
                cur[field] = bool(patch[field])

        chat = patch.get("chat")
        if isinstance(chat, dict):
            if chat.get("provider") in ("lan", "claude", "openai"):
                cur["chat"]["provider"] = chat["provider"]
            for k in ("model", "systemPrompt"):
                if isinstance(chat.get(k), str):
                    cur["chat"][k] = chat[k]

        keys = patch.get("apiKeys")
        if isinstance(keys, dict):
            # LAN devices can use the app but must not see or replace keys.
            if not self._is_local():
                return self._err(403, "API keys cannot be changed from another device")
            for name in ("claude", "openai"):
                if name not in keys:
                    continue
                v = keys[name]
                if v is None:
                    cur["apiKeys"][name] = ""
                elif isinstance(v, str) and v.strip():
                    cur["apiKeys"][name] = v.strip()

        saved = store.save_settings(cur)
        self._json(200, {
            **public_settings(saved, self._is_local()),
            "restartRequired": bool(saved.get("lanAccess")) != was_lan,
        })

    # ── API: chats ───────────────────────────────────────────────────────
    def list_chats(self):
        self._json(200, {"chats": store.chat_index()})

    def get_chat(self, chat_id):
        if not store.valid_id(chat_id):
            return self._err(400, "invalid chat id")
        chat = store.get_chat(chat_id)
        if chat is None:
            return self._err(404, "chat not found")
        self._json(200, chat)

    def put_chat(self, chat_id):
        if not store.valid_id(chat_id):
            return self._err(400, "invalid chat id")
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            return self._err(400, "chat needs a messages array")
        data["id"] = chat_id
        try:
            entry = store.put_chat(data)
        except ValueError as e:
            return self._err(400, str(e))
        self._json(200, {"chat": entry})

    def export_chats(self):
        self._json(200, {
            "format": "lilchat",
            "version": 1,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "chats": store.all_chats(),
        })

    # ── logging ──────────────────────────────────────────────────────────
    def log_request(self, code="-", size="-"):
        # self.command / self.path can be None when the request line itself
        # failed to parse; logging must not raise on that.
        cmd = self.command or "-"
        raw = self.path or "-"
        path = raw if len(raw) <= 60 else raw[:57] + "..."
        print(f'{time.strftime("%H:%M:%S")}  {self.client_address[0]:<15}  '
              f'{cmd:<4} {path:<60} {code}', flush=True)

    def log_error(self, fmt, *args):
        print(f'{time.strftime("%H:%M:%S")}  {self.client_address[0]:<15}  !! '
              + (fmt % args), flush=True)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True          # Ctrl+C / app quit exits even mid-stream
    allow_reuse_address = True     # restart without "address in use"

    def handle_error(self, request, client_address):
        # Browsers open speculative connections and drop them; that is not a
        # traceback-worthy event.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError,
                            ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


# ── settings helpers ─────────────────────────────────────────────────────
def settings_llm_url() -> str:
    return store.load_settings().get("llmBaseUrl", "")


def clean_url(value, field: str) -> str:
    v = (value or "").strip().rstrip("/")
    if v and not re.match(r"^https?://[^\s]+$", v):
        raise ValueError(f"{field} must start with http:// or https://")
    return v


def public_settings(s: dict, can_edit_keys: bool) -> dict:
    """The settings shape the browser sees: keys only as set/unset."""
    out = copy.deepcopy(s)
    keys = out.get("apiKeys", {})
    out["apiKeys"] = {k: {"set": bool(keys.get(k))} for k in ("claude", "openai")}
    out["canEditKeys"] = can_edit_keys
    ip = lan_ip()
    out["lanUrl"] = f"http://{ip}:{PORT}/" if ip else ""
    return out


def lan_ip_banner():
    ip = lan_ip()
    if ip:
        print(f"  on LAN  : http://{ip}:{PORT}/")


if __name__ == "__main__":
    store.ensure_layout()
    s = store.load_settings()
    print(f"lilchat  →  http://localhost:{PORT}/")
    lan_ip_banner()
    print(f"  LLM     : {s.get('llmBaseUrl') or '(not set)'}")
    print(f"  SearXNG : {s.get('searxngUrl') or '(not set)'}")
    print(f"  Data    : {store.data_dir()}")
    print(f"  UI file : {CHAT_HTML}" + ("" if os.path.exists(CHAT_HTML) else "   !! NOT FOUND"))
    print(flush=True)
    try:
        Server(("", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
