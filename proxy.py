#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""lilchat server: serves the UI and relays everything the UI needs.

The page only ever talks to its own origin (this server). Upstream URLs and
API keys live in settings.json and are added here, server-side, so they never
travel to the browser.

Routes
    GET  /                          chat.html
    GET  /fetch?url=…               page text (readability-lite)
    GET  /search?q=…&lang=…         search: keyed provider first, SearXNG fallback
    GET  /api/search-test?q=…       one query, reports which backend answered
    POST /v1/…                      local OpenAI-compatible model relay
    POST /proxy/anthropic/v1/messages      Claude relay, key added here
    POST /proxy/openai/v1/chat/completions OpenAI relay, key added here
    GET  /api/status                one-shot reachability check
    GET  /api/settings              settings (keys reported as set/unset)
    PUT  /api/settings              partial update
    POST /api/getting-started       (re)create the guide mode and its chat
    GET  /api/chats                 chat index
    GET  /api/chats/<id>            one chat
    PUT  /api/chats/<id>            create or overwrite one chat
    DELETE /api/chats/<id>          move one chat to the Trash
    DELETE /api/folders/<mode>/<f>  drop a folder to the Trash; its chats stay
    GET    /api/trash               what is in the Trash (chats, modes, folders)
    POST   /api/trash/<tid>/restore put one item back (a mode brings its chats)
    DELETE /api/trash/<tid>         delete one item for good
    DELETE /api/trash               empty the Trash for good
    POST   /api/chats/<id>/migrate  file a long chat and start "RE: <title>" with a summary
    GET  /api/export                every chat, in the export format

Run standalone for development:  python3 proxy.py
"""

from __future__ import annotations

import base64
import copy
import gzip
import html
import ipaddress
import json
import os
import queue
import re
import select
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import attachments
import searxng_manager
import store

PORT = 8889
HERE = os.path.dirname(os.path.abspath(__file__))

# Any write carries this header. Cross-origin JS cannot add a custom header
# without a CORS preflight, and preflights are never answered here.
WRITE_HEADER = "X-Lilchat"

MAX_BODY = 32 * 1024 * 1024          # a chat with very long pastes still fits
CHUNK = 1024                          # stream granularity (same as before)

# Upstreams. Module-level so tests can point them at a stub.
ANTHROPIC_BASE = "https://api.anthropic.com"
OPENAI_BASE = "https://api.openai.com"
BRAVE_BASE = "https://api.search.brave.com"
TAVILY_BASE = "https://api.tavily.com"
SERPER_BASE = "https://google.serper.dev"

SEARCH_TIMEOUT = 12                   # seconds per provider
MAX_FETCH_BYTES = 2_000_000            # a page, not a video
MAX_FETCH_CHARS = 20_000               # the client keeps ~3,000 of it
SEARCH_RESULTS = 5                    # results kept for the model's context

# Domains worth preferring when a blog and an official body answer the same
# question: statistics offices, agencies, wire services, encyclopedias.
# Suffix match, so bls.gov, census.gov and friends are covered by ".gov".
AUTHORITATIVE_SUFFIXES = (".gov", ".gov.uk", ".gov.au", ".gov.ca", ".mil", ".edu")
AUTHORITATIVE_HOSTS = {
    "who.int", "un.org", "imf.org", "worldbank.org", "oecd.org", "europa.eu",
    "ecb.europa.eu", "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk",
    "nytimes.com", "ft.com", "wsj.com", "bloomberg.com", "theguardian.com",
    "economist.com", "npr.org", "cnbc.com", "aljazeera.com", "cbc.ca",
    "abc.net.au", "wikipedia.org", "britannica.com", "nature.com", "science.org",
}

MODELS_TTL = 30                       # seconds; only avoids repeat fetches while
                                      # the mode editor is open. Nothing polls.
_models_cache: dict = {}

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def slow_ms() -> None:
    """LILCHAT_SLOW_MS adds a delay to save/delete/restore/import.

    Only for looking at the busy overlay on a fast machine: with 1500 set, a
    mode save takes 1.5 s and the "Saving…" sheet stays up long enough to see.
    """
    try:
        ms = int(os.environ.get("LILCHAT_SLOW_MS", "0") or 0)
    except ValueError:
        ms = 0
    if ms > 0:
        time.sleep(min(ms, 10_000) / 1000.0)


PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def is_private_target(url: str) -> bool:
    """True for loopback, LAN, link-local and other non-public targets.

    Used two ways: the page refuses to auto-fetch these from a chat, and
    /fetch refuses them for other devices, so a phone on the same network
    cannot ask lilchat to probe the Mac or the router.
    """
    try:
        parts = urllib.parse.urlsplit(url if "//" in url else "//" + url)
    except ValueError:
        return True
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith(PRIVATE_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False                     # a public name; resolution happens later
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never onto a private address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if is_private_target(newurl):
            raise urllib.error.HTTPError(
                newurl, code, "redirect to a private address refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def browser_headers(url: str) -> dict:
    """Ordinary Chrome request headers.

    Nothing here is a bypass: these are the headers Chrome itself sends when
    you open a page, which is what a "read this page for me" feature should
    look like. No cookies, no tokens, no clever casing.
    """
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}/" if parts.scheme and parts.netloc else ""
    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                   "image/avif,image/webp,*/*;q=0.8"),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",     # decoded below
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Connection": "close",
    }
    if origin:
        headers["Referer"] = origin          # as if you clicked through from the site
    return headers


def resource_path(name: str) -> str:
    """chat.html lives next to the sources in development and in the
    PyInstaller bundle (sys._MEIPASS) once packaged."""
    base = getattr(sys, "_MEIPASS", HERE)
    return os.path.join(base, name)


CHAT_HTML = resource_path("chat.html")


# ── network helpers ──────────────────────────────────────────────────────
_ips_cache: tuple[float, set[str]] = (0.0, set())


_lan_cache = (0.0, None)


def lan_ip() -> str | None:
    """Best-effort LAN address. No packets are sent (UDP connect only sets
    the route's source address). Cached: it is read for every settings reply."""
    global _lan_cache
    now = time.time()
    if _lan_cache[1] and now - _lan_cache[0] < 60:
        return _lan_cache[1]
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        ip = None
    _lan_cache = (now, ip)
    return ip


# Names resolved for the local host. Filled once, in the background: a plain
# getaddrinfo() of the machine's own name can block for *seconds* when the
# resolver is slow or a VPN is up, and it used to run inside the guard on every
# request — which is what made /api/settings and /api/chats look like they
# hung for five seconds. Nothing on a request path may wait for DNS.
_resolved_names: set[str] = set()
_names_ready = threading.Event()


def _resolve_local_names() -> None:
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _resolved_names.add(info[4][0])
    except Exception:
        pass
    finally:
        _names_ready.set()


threading.Thread(target=_resolve_local_names, name="lilchat-dns", daemon=True).start()


def local_names() -> set[str]:
    """Host header values that mean 'this machine'. Never blocks."""
    names = {"localhost", "127.0.0.1", "::1"}
    ip = lan_ip()                      # cached; a UDP connect, no DNS
    if ip:
        names.add(ip)
    host = (socket.gethostname() or "").lower()
    if host:
        names.add(host)
        names.add(host + ".local")
    names |= _resolved_names          # whatever the resolver found, if anything
    return names


def host_of(url: str) -> tuple[str, int]:
    u = urllib.parse.urlsplit(url if "//" in url else "//" + url)
    port = u.port or (443 if u.scheme == "https" else 80)
    return (u.hostname or "localhost"), port


_status_cache = (0.0, None)              # (when, payload)  — 2 s is enough


def port_open(url: str, timeout: float = 0.5) -> bool:
    if not url:
        return False
    try:
        host, port = host_of(url)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ── search backends ──────────────────────────────────────────────────────
# One normalized shape for everything: {title, url, content}. The page and the
# model's prompt builder don't care which backend answered.

def region_parts(region: str):
    """'en-US' -> ('US', 'en'); 'auto' or junk -> (None, None)."""
    r = (region or "").strip()
    if not r or r == "auto" or "-" not in r:
        return None, None
    lang, _, country = r.partition("-")
    return (country.upper() or None), (lang.lower() or None)


def _http_json(url: str, headers: dict, body=None, timeout: float = SEARCH_TIMEOUT):
    """Tiny JSON client. Returns (data, error_message)."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    for k, v in headers.items():
        req.add_header(k, v)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return None, (upstream_message(raw) or f"HTTP {e.code}")
    except Exception as e:
        host = urllib.parse.urlsplit(url).hostname or url
        return None, f"{host} unreachable: {e}"


def _clean_results(rows) -> list[dict]:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or "").strip()
        title = str(r.get("title") or "").strip()
        if not url.startswith("http") or not title:
            continue
        out.append({"title": title[:200], "url": url,
                    "content": str(r.get("content") or "").strip()[:300],
                    "auth": is_authoritative(url)})
        if len(out) >= SEARCH_RESULTS:
            break
    return out


def host_of_url(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_authoritative(url: str) -> bool:
    host = host_of_url(url)
    if not host:
        return False
    if any(host == s.lstrip(".") or host.endswith(s) for s in AUTHORITATIVE_SUFFIXES):
        return True
    return any(host == h or host.endswith("." + h) for h in AUTHORITATIVE_HOSTS)


def rank_results(results: list[dict]) -> list[dict]:
    """Official/known-good domains first, engine order otherwise.

    sorted() is stable, so within each group the engine's own ranking survives.
    """
    return sorted(results, key=lambda r: 0 if r.get("auth") else 1)


def choose_results(results: list[dict], per_domain: int = 2, total: int = 3) -> list[dict]:
    """The handful of results worth sending to the model.

    When at least two authoritative results exist, only those are sent: a
    blog repeating last quarter's numbers is worse than no result, because
    the model quotes it. Otherwise the general list pads it out.
    """
    ranked = rank_results(results)
    auth = [r for r in ranked if r.get("auth")]
    pool = auth if len(auth) >= 2 else ranked
    out = cap_per_domain(pool, per_domain)[:total]

    # Two official results from the same site can leave the model with only
    # landing pages. Pad to three, but only with a result whose snippet has
    # a figure in it, and from a domain not already represented.
    if len(out) < total:
        seen = {host_of_url(r.get("url", "")) for r in out}
        for r in ranked:
            if r in out:
                continue
            host = host_of_url(r.get("url", ""))
            if host in seen:
                continue
            if not re.search(r"\d", str(r.get("content") or "")):
                continue
            out.append(r)
            seen.add(host)
            if len(out) >= total:
                break
    return out


def cap_per_domain(results: list[dict], per_domain: int = 2) -> list[dict]:
    """At most N results from any one host, so the three sent to the model are
    not three pages from the same site."""
    out, seen = [], {}
    for r in results:
        host = host_of_url(r.get("url", ""))
        if seen.get(host, 0) >= per_domain:
            continue
        seen[host] = seen.get(host, 0) + 1
        out.append(r)
    return out


# How each keyed provider asks for "the past month". Only the engines whose
# parameter name and value are documented are listed; anything else is skipped
# rather than guessed.
FRESHNESS_PARAM = {"brave": ("freshness", "pm"),
                   "tavily": ("time_range", "month"),
                   "serper": ("tbs", "qdr:m")}


def provider_search(provider: str, key: str, query: str, region: str, fresh: bool = False):
    """Brave / Tavily / Serper. Returns (results, error).

    Endpoints and response shapes are the ones documented in late 2026; the
    Settings → Test search button is the quickest way to confirm a key and a
    provider still agree.
    """
    country, lang = region_parts(region)
    fresh_kv = FRESHNESS_PARAM.get(provider) if fresh else None

    if provider == "brave":
        qs = {"q": query, "count": str(SEARCH_RESULTS)}
        if country:
            qs["country"] = country
        if lang:
            qs["search_lang"] = lang
        if fresh_kv:
            qs[fresh_kv[0]] = fresh_kv[1]
        url = f"{BRAVE_BASE}/res/v1/web/search?" + urllib.parse.urlencode(qs)
        data, err = _http_json(url, {"Accept": "application/json",
                                     "X-Subscription-Token": key})
        rows = ((data or {}).get("web") or {}).get("results") or []
        results = _clean_results({"title": r.get("title"), "url": r.get("url"),
                                  "content": r.get("description", "")} for r in rows)
        return results, err

    if provider == "tavily":
        body = {"api_key": key, "query": query, "max_results": SEARCH_RESULTS,
                "search_depth": "basic"}
        if fresh_kv:
            body[fresh_kv[0]] = fresh_kv[1]
        data, err = _http_json(f"{TAVILY_BASE}/search", {"Accept": "application/json"}, body)
        results = _clean_results((data or {}).get("results") or [])
        return results, err

    if provider == "serper":
        body = {"q": query, "num": SEARCH_RESULTS}
        if country:
            body["gl"] = country.lower()
        if lang:
            body["hl"] = lang
        if fresh_kv:
            body[fresh_kv[0]] = fresh_kv[1]
        data, err = _http_json(f"{SERPER_BASE}/search",
                               {"X-API-KEY": key, "Accept": "application/json"}, body)
        rows = (data or {}).get("organic") or []
        results = _clean_results({"title": r.get("title"), "url": r.get("link"),
                                  "content": r.get("snippet", "")} for r in rows)
        return results, err

    return [], "unknown provider"


def searx_search(base: str, query: str, region: str, time_range: str = ""):
    """SearXNG's JSON API. Returns (results, error)."""
    qs = {"q": query, "format": "json"}
    if region and region != "auto":
        qs["language"] = region            # en-US, de-DE, … SearXNG accepts both
    if time_range:
        qs["time_range"] = time_range      # day | week | month | year
    url = f"{base.rstrip('/')}/search?" + urllib.parse.urlencode(qs)
    data, err = _http_json(url, {"Accept": "application/json"})
    results = _clean_results((data or {}).get("results") or [])
    return results, err


def run_search(query: str, region: str = "", fresh: bool = False):
    """Keyed provider first (if a key is saved), SearXNG second.

    `fresh` asks for the past month for news-style questions; if that returns
    nothing the same query is asked again without the limit, once.
    Returns (payload, error). payload = {results, backend, fallback, timeRange}.
    """
    s = store.load_settings()
    region = (region or s.get("searchRegion") or "en-US").strip()
    provider = s.get("searchProvider", "none")
    key = s.get("apiKeys", {}).get("search", "")
    notes = []
    window = "month" if fresh else ""

    if provider in ("brave", "tavily", "serper") and key:
        results, err = provider_search(provider, key, query, region, fresh=bool(window))
        used = window
        if not results and window:
            results, err = provider_search(provider, key, query, region)
            used = ""
        if results:
            return {"results": choose_results(results), "backend": provider,
                    "fallback": False, "timeRange": used}, ""
        notes.append(f"{provider}: {err or 'no results'}")

    base = s.get("searxngUrl", "")
    if not base:
        notes.append("no SearXNG URL set (Settings → Search)")
        return None, "; ".join(notes)

    # Lazy start: SearXNG is not running until a search actually needs it. It
    # stops itself after IDLE_SECONDS; an instance already listening (your own
    # `searxng`, a development override) is used as-is and never stopped.
    try:
        import searxng_manager
        ok, why = searxng_manager.ensure(s)
        if not ok:
            notes.append(f"SearXNG: {why}")
            return None, "; ".join(notes)
    except Exception as e:                      # never let this break search
        print(f"lilchat: could not start SearXNG: {e}", flush=True)

    used = window
    results, err = searx_search(base, query, region, time_range=window) if window else (None, "")
    if not results:
        # Nothing in the past month (or no limit asked): ask again unfiltered.
        used = ""
        results, err = searx_search(base, query, region)
    if results:
        return {"results": choose_results(results), "backend": "searxng",
                "fallback": bool(notes), "timeRange": used}, ""
    notes.append(f"SearXNG: {err or 'no results'}")
    return None, "; ".join(notes)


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
        if path == "/api/modes":
            return self.list_modes()
        if path == "/api/models":
            return self.api_models(parsed)
        if path == "/api/search-test":
            return self.api_search_test(parsed)
        if path == "/api/ocr-progress":
            return self.ocr_progress()
        if path == "/api/chats":
            return self.list_chats()
        if path.startswith("/api/chats/"):
            return self.get_chat(path[len("/api/chats/"):])
        if path == "/api/trash":
            return self._json(200, {"items": store.trash_list()})
        if path == "/api/export":
            return self.export_chats()
        if path == "/api/about":
            return self._json(200, app_info())
        if path in ("/license", "/third-party-notices"):
            name = "LICENSE" if path == "/license" else "THIRD_PARTY_NOTICES.txt"
            text = read_document(name)
            if text is None:
                return self._err(404, f"{name} is not in this build")
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return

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
        if parsed.path == "/api/getting-started":
            return self.restore_getting_started()
        if parsed.path == "/api/timing":
            return self.client_timing()
        if parsed.path == "/api/client-log":
            return self.client_log()
        if parsed.path == "/api/searxng-start":
            return self.start_searxng()
        if parsed.path == "/api/extract":
            return self.api_extract()
        if parsed.path.startswith("/api/trash/") and parsed.path.endswith("/restore"):
            return self.restore_trash(parsed.path[len("/api/trash/"):-len("/restore")])
        if parsed.path.startswith("/api/chats/") and parsed.path.endswith("/migrate"):
            return self.migrate_chat(parsed.path[len("/api/chats/"):-len("/migrate")])
        self._err(404, "not found")

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return
        if parsed.path == "/api/settings":
            return self.put_settings()
        if parsed.path == "/api/modes":
            return self.put_modes()
        if parsed.path.startswith("/api/chats/"):
            return self.put_chat(parsed.path[len("/api/chats/"):])
        self._err(404, "not found")

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return
        if parsed.path == "/api/trash":
            return self.empty_trash()
        if parsed.path.startswith("/api/trash/"):
            return self.purge_trash(parsed.path[len("/api/trash/"):])
        if parsed.path.startswith("/api/modes/"):
            return self.delete_mode(parsed.path[len("/api/modes/"):])
        if parsed.path.startswith("/api/folders/"):
            rest = parsed.path[len("/api/folders/"):]
            mode_id, _, folder_id = rest.partition("/")
            if not (store.valid_id(mode_id) and store.valid_id(folder_id)):
                return self._err(400, "invalid folder id")
            slow_ms()
            try:
                store.delete_folder(mode_id, folder_id)     # folder goes to the Trash
            except ValueError as e:
                return self._err(400, str(e))
            return self._json(200, {"ok": True, "trashed": True})
        if parsed.path.startswith("/api/chats/"):
            cid = parsed.path[len("/api/chats/"):]
            if not store.valid_id(cid):
                return self._err(400, "invalid chat id")
            slow_ms()
            store.delete_chat(cid)          # moves it to the Trash
            return self._json(200, {"ok": True, "trashed": True})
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
        """Plain readable text of a page, or an honest reason why not.

        The reason matters: "no readable text" hid a 403 from bls.gov, which
        is a completely different problem (and a different fix) from a page
        that parsed to nothing.
        """
        target = urllib.parse.parse_qs(parsed.query).get("url", [None])[0]
        if not target:
            return self._err(400, "missing url")
        if is_private_target(target) and not self._is_local():
            return self._err(403, "private addresses are only readable on this Mac")
        try:
            req = urllib.request.Request(target, headers=browser_headers(target))
            opener = urllib.request.build_opener(_CheckedRedirects)
            with opener.open(req, timeout=10) as r:
                raw = r.read(MAX_FETCH_BYTES)
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                charset = r.headers.get_content_charset() or "utf-8"
                body = raw.decode(charset, errors="ignore")
            for tag in ("script", "style", "noscript", "nav", "footer", "header", "form"):
                body = re.sub(rf"<{tag}[\s\S]*?</{tag}>", " ", body, flags=re.I)
            body = re.sub(r"<(br|/p|/div|/li|/h[1-6]|/tr)[^>]*>", "\n", body, flags=re.I)
            body = re.sub(r"<[^>]+>", " ", body)
            text = re.sub(r"[ \t\r\f\v]+", " ", html.unescape(body))
            text = re.sub(r"\n\s*\n+", "\n", text).strip()[:MAX_FETCH_CHARS]
            if len(text) < 80:
                return self._send(502, "no readable text")
            self._send(200, text)
        except urllib.error.HTTPError as e:
            # The status is the story: 403 = the site refused us.
            self.close_connection = True
            self._send(502, f"HTTP {e.code}")
        except urllib.error.URLError as e:
            self.close_connection = True
            self._send(502, f"unreachable ({e.reason})")
        except Exception as e:
            self.close_connection = True
            self._send(502, f"failed ({type(e).__name__})")

    def search(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        query = (qs.get("q") or [""])[0].strip()
        if not query:
            return self._err(400, "missing q")
        lang = (qs.get("lang") or [""])[0].strip()
        fresh = (qs.get("fresh") or [""])[0] in ("1", "true", "yes")
        payload, err = run_search(query, lang, fresh=fresh)
        if payload is None:
            return self._err(502, err or "search failed")
        self._json(200, payload)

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

        # The upstream read stays blocking, with the same generous timeout as
        # before: a slow prefill can sit silent for 30 s or more, and a timeout
        # on the socket file would poison http.client's reader for good.
        #
        # A small pump thread reads whatever arrives and hands it over through
        # a queue. This thread flushes each piece and polls the queue with a
        # short wait, which is where it notices that the browser pressed Stop.
        chunks: "queue.Queue" = queue.Queue()
        end = object()

        def pump():
            try:
                while True:
                    data = resp.read1(CHUNK)       # returns on any data
                    if not data:
                        break
                    chunks.put(data)
            except Exception as exc:               # closed under us, reset, …
                chunks.put(exc)
            finally:
                chunks.put(end)

        reader = threading.Thread(target=pump, name="lilchat-stream", daemon=True)
        reader.start()

        try:
            while True:
                if self._client_gone():
                    print("lilchat: client stopped generating; closing upstream", flush=True)
                    break
                try:
                    item = chunks.get(timeout=0.25)
                except queue.Empty:
                    continue
                if item is end:
                    break
                if isinstance(item, BaseException):
                    print(f"lilchat: upstream stream ended early: {item!r}", flush=True)
                    break
                try:
                    self.wfile.write(item)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    print("lilchat: client went away; closing upstream", flush=True)
                    break
        finally:
            # Shut the upstream down so the model server stops computing, and
            # so the pump thread (blocked in read) returns instead of leaking.
            try:
                resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)   # private, guarded
            except Exception:
                pass
            try:
                resp.close()
            except Exception:
                pass

    def _client_gone(self) -> bool:
        """True when the browser closed its end of the streaming response."""
        sock = getattr(self, "connection", None)
        if sock is None:
            return False
        try:
            ready, _, _ = select.select([sock], [], [], 0)
            if not ready:
                return False
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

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
        resp, err = self._upstream(ANTHROPIC_BASE + parsed.path[len("/proxy/anthropic"):],
                                   "POST", body, headers)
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
        resp, err = self._upstream(OPENAI_BASE + parsed.path[len("/proxy/openai"):],
                                   "POST", body, headers)
        if err:
            code, payload, ctype = err
            return self._send(code, payload, ctype)
        with resp:
            self._relay_response(resp)

    # ── API: settings ────────────────────────────────────────────────────
    def api_status(self):
        global _status_cache
        s = store.load_settings()
        provider = s.get("searchProvider", "none")
        key_set = bool(s.get("apiKeys", {}).get("search"))

        # Two connects, in parallel: a model host on another machine that has
        # gone to sleep must not add its timeout to the other check's.
        now = time.time()
        cached = _status_cache[1]
        if cached and now - _status_cache[0] < 2 and cached.get("_for") == (
                s.get("llmBaseUrl", ""), s.get("searxngUrl", "")):
            return self._json(200, {k: v for k, v in cached.items() if k != "_for"})

        results = {}

        def probe(name, url):
            results[name] = port_open(url)

        threads = [threading.Thread(target=probe, args=(n, s.get(k, "")), daemon=True)
                   for n, k in (("llm", "llmBaseUrl"), ("searxng", "searxngUrl"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=1.2)

        searx_ok = bool(results.get("searxng"))
        payload = {
            "llm": bool(results.get("llm")),
            "searxng": searx_ok,
            "llmUrl": s.get("llmBaseUrl", ""),
            "searxngUrl": s.get("searxngUrl", ""),
            "searxngConfigured": bool(s.get("searxngUrl")),
            "searchProvider": provider,
            "searchKeySet": key_set,
            # What would answer the next search, and whether it looks usable.
            "searchBackend": provider if (provider != "none" and key_set) else
                             ("searxng" if s.get("searxngUrl") else "none"),
            "searchOk": key_set if provider != "none" else searx_ok,
        }
        _status_cache = (time.time(), {**payload, "_for": (
            s.get("llmBaseUrl", ""), s.get("searxngUrl", ""))})
        self._json(200, payload)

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

        if "searchRegion" in patch:
            if patch["searchRegion"] not in store.SEARCH_REGIONS:
                return self._err(400, "unknown region")
            cur["searchRegion"] = patch["searchRegion"]
        if "searchProvider" in patch:
            if patch["searchProvider"] not in store.SEARCH_PROVIDERS:
                return self._err(400, "unknown search provider")
            cur["searchProvider"] = patch["searchProvider"]
        if "maxDocChars" in patch:
            try:
                chars = int(patch["maxDocChars"])
            except (TypeError, ValueError):
                return self._err(400, "maxDocChars must be a number")
            if not (store.MIN_DOC_CHARS <= chars <= store.MAX_DOC_CHARS):
                return self._err(400, f"maxDocChars must be between "
                                       f"{store.MIN_DOC_CHARS:,} and {store.MAX_DOC_CHARS:,}")
            cur["maxDocChars"] = chars

        chat = patch.get("chat")
        if isinstance(chat, dict):
            if chat.get("provider") in ("lan", "claude", "openai"):
                cur["chat"]["provider"] = chat["provider"]
            for k in ("model", "systemPrompt"):
                if isinstance(chat.get(k), str):
                    cur["chat"][k] = chat[k]

        ui = patch.get("ui")
        if isinstance(ui, dict):
            # last mode, last chat + whether the chat list was folded away
            last = ui.get("lastMode")
            if isinstance(last, str) or last is None:
                cur["ui"]["lastMode"] = last
            last_chat = ui.get("lastChat")
            if isinstance(last_chat, str) or last_chat is None:
                cur["ui"]["lastChat"] = last_chat
            if "chatPanelCollapsed" in ui:
                cur["ui"]["chatPanelCollapsed"] = bool(ui["chatPanelCollapsed"])
            if "guideShown" in ui:
                cur["ui"]["guideShown"] = bool(ui["guideShown"])

        keys = patch.get("apiKeys")
        if isinstance(keys, dict):
            # LAN devices can use the app but must not see or replace keys.
            if not self._is_local():
                return self._err(403, "API keys cannot be changed from another device")
            for name in ("claude", "openai", "search"):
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

    # ── API: modes ───────────────────────────────────────────────────────
    def list_modes(self):
        self._json(200, {"modes": store.load_modes()})

    def put_modes(self):
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        modes = data.get("modes") if isinstance(data, dict) else data
        if not isinstance(modes, list):
            return self._err(400, "expected a list of modes")
        slow_ms()
        try:
            saved = store.save_modes(modes)
        except ValueError as e:
            return self._err(400, str(e))
        self._json(200, {"modes": saved})

    def delete_mode(self, mode_id):
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        move_to = data.get("moveTo") if isinstance(data, dict) else None
        slow_ms()
        try:
            store.delete_mode(mode_id, move_to)             # mode and unmoved chats go to the Trash
        except ValueError as e:
            return self._err(400, str(e))
        self._json(200, {"ok": True, "trashed": True})

    # ── API: Trash ───────────────────────────────────────────────────────
    # Deletes move items here (store.delete_*); these routes restore them or
    # remove them for good.
    def restore_trash(self, tid):
        if not store.valid_id(tid):
            return self._err(400, "invalid Trash id")
        slow_ms()
        try:
            report = store.restore_trash(tid)
        except ValueError as e:
            return self._err(409, str(e))
        self._json(200, report)

    def purge_trash(self, tid):
        if not store.valid_id(tid):
            return self._err(400, "invalid Trash id")
        slow_ms()
        try:
            removed = store.purge_trash(tid)
        except ValueError as e:
            return self._err(404, str(e))
        self._json(200, {"ok": True, "removed": removed})

    def empty_trash(self):
        slow_ms()
        try:
            removed = store.empty_trash()
        except OSError as e:
            return self._err(500, f"Could not empty the Trash: {e}")
        self._json(200, {"ok": True, "removed": removed})

    # ── API: migrating a long chat ───────────────────────────────────────
    def migrate_chat(self, chat_id):
        if not store.valid_id(chat_id):
            return self._err(400, "invalid chat id")
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        summary = data.get("summary") if isinstance(data, dict) else None
        if not isinstance(summary, str) or not summary.strip():
            return self._err(400, "summary is required")
        slow_ms()
        try:
            report = store.migrate_chat(chat_id, summary)
        except ValueError as e:
            return self._err(400, str(e))
        self._json(200, report)

    # ── API: models ──────────────────────────────────────────────────────
    def api_models(self, parsed):
        provider = (urllib.parse.parse_qs(parsed.query).get("provider") or ["lan"])[0]
        self._json(200, models_for(provider))

    # ── API: search test ─────────────────────────────────────────────────
    def api_search_test(self, parsed):
        q = (urllib.parse.parse_qs(parsed.query).get("q") or [""])[0].strip()[:200]
        q = q or "latest news"
        fresh = (urllib.parse.parse_qs(parsed.query).get("fresh") or [""])[0] in ("1", "true")
        payload, err = run_search(q, fresh=fresh)
        if payload is None:
            return self._json(200, {"ok": False, "query": q, "backend": "", "count": 0,
                                    "first": "", "error": err, "timeRange": ""})
        first = payload["results"][0]["title"] if payload["results"] else ""
        self._json(200, {"ok": True, "query": q, "backend": payload["backend"],
                         "fallback": bool(payload.get("fallback")),
                         "timeRange": payload.get("timeRange", ""),
                         "count": len(payload["results"]), "first": first, "error": ""})

    # ── API: getting started ─────────────────────────────────────────────
    def restore_getting_started(self):
        slow_ms()
        try:
            out = store.restore_getting_started()
        except (OSError, ValueError) as e:
            return self._err(500, str(e))
        self._json(200, out)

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
        if self.headers.get("X-Import") == "1":
            slow_ms()               # imports go chat by chat; show the sheet
        data["id"] = chat_id
        try:
            entry = store.put_chat(data)
        except ValueError as e:
            return self._err(400, str(e))
        self._json(200, {"chat": entry})

    def export_chats(self):
        self._json(200, export_payload())

    def client_timing(self):
        """Timings from the page, written to the app log.

        The page cannot write files, and a slow step (a model host that is
        asleep, a missing SearXNG) is invisible from the server side alone.
        """
        raw = self._json_body()
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        if not isinstance(data, dict):
            return self._err(400, "expected a JSON object")
        label = str(data.get("label") or "")[:40]
        ui = data.get("ui") if isinstance(data.get("ui"), list) else []
        net = data.get("net") if isinstance(data.get("net"), list) else []

        parts = []
        for item in ui[:20]:
            if isinstance(item, dict):
                parts.append(f"{str(item.get('name'))[:24]}@{item.get('at')}ms")
        if parts:
            print(f"timing {label or '-'}  ui: " + "  ".join(parts), flush=True)
        if net:
            slow = sorted((n for n in net if isinstance(n, dict)),
                          key=lambda n: -float(n.get("ms") or 0))[:12]
            print("timing " + (label or "-") + "  net: " + "  ".join(
                f"{str(n.get('url'))[:44]}={n.get('ms')}ms/{n.get('status')}" for n in slow),
                flush=True)
        self._json(200, {"ok": True})

    def client_log(self):
        """Lines the page wants in the app log.

        Used by Settings → About → Scroll diagnostics (every wheel event for
        ten seconds) and by the search check (which words it compared). The
        page cannot write files, and these are the only way to see what the
        webview actually received.
        """
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        if not isinstance(data, dict):
            return self._err(400, "expected a JSON object")
        label = str(data.get("label") or "note")[:24].replace(" ", "-")
        text = data.get("text")
        if isinstance(text, list):
            for ev in text[:500]:
                if isinstance(ev, dict):
                    line = "client " + label + ": " + json.dumps(ev, ensure_ascii=False)[:400]
                    _remember_client_log(line)
                    print(line, flush=True)
        elif text is not None:
            line = f"client {label}: {str(text)[:2000]}"
            _remember_client_log(line)
            print(line, flush=True)
        self._json(200, {"ok": True})

    def api_extract(self):
        """Read a document the browser picked (LAN clients have no native dialog).

        Body: {"name": "report.pdf", "b64": "..."} -> gather()-shaped result.
        With "ocr": true the pages are read with Vision (progress is pushed on
        /api/ocr-progress). With "op": "pages" and "pages": [2, 5] those pages
        come back as pictures for a vision model.
        """
        raw = self._json_body()
        if raw is None:
            return
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self._err(400, "invalid JSON")
        if not isinstance(data, dict):
            return self._err(400, "expected a JSON object")
        name = os.path.basename(str(data.get("name") or ""))[:200]
        b64 = data.get("b64")
        if not name or not isinstance(b64, str) or not b64:
            return self._err(400, "name and b64 are required")
        if len(b64) > 28_000_000:
            return self._err(413, "file too large")
        try:
            blob = base64.b64decode(b64, validate=False)
        except Exception:
            return self._err(400, "b64 is not base64")
        if len(blob) > attachments.MAX_IMAGE_FILE_BYTES:
            return self._err(413, "file too large")
        ext = os.path.splitext(name)[1].lower()
        try:
            if data.get("op") == "pictures":
                return self._json(200, attachments.read_docx_pictures(data=blob, name=name))
            if data.get("op") == "pages":
                pages = data.get("pages")
                return self._json(200, attachments.read_pdf_pages(
                    data=blob, name=name, pages=pages[:40] if isinstance(pages, list) else []))
            if data.get("ocr") is True:
                return self._json(200, attachments.read_ocr(data=blob, name=name))
            if ext in attachments.DOC_EXTS and len(blob) > attachments.MAX_DOC_BYTES:
                return self._json(200, {"files": [], "skipped": [{"name": name, "reason": "larger than 20 MB"}],
                                        "pendingOcr": [], "chars": 0, "tokens": 0})
            return self._json(200, attachments.read_named(name, data=blob))
        except Exception as e:                  # never 500 on a bad document
            return self._json(200, {"files": [], "skipped": [{"name": name, "reason": f"could not read it ({e})"}],
                                    "pendingOcr": [], "chars": 0, "tokens": 0})

    def ocr_progress(self):
        """Server-sent progress of the scan being read (EventSource on the page).

        Each state change is pushed; the page never polls. The stream ends
        when the page closes it (it does when the scan returns) or after a
        short quiet spell once a scan has finished.
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last = None
        saw_active = False
        idle_since = None
        deadline = time.time() + 900
        try:
            while time.time() < deadline:
                snap = attachments.ocr_snapshot()
                payload = json.dumps({"done": snap["done"], "total": snap["total"],
                                      "active": snap["active"], "name": snap["name"],
                                      "error": snap["error"]})
                if payload != last:
                    self.wfile.write(f"data: {payload}\n\n".encode())
                    self.wfile.flush()
                    last = payload
                if snap["active"]:
                    saw_active = True
                    idle_since = None
                elif saw_active:
                    idle_since = idle_since or time.time()
                    if time.time() - idle_since > 1.5:
                        break
                if self._client_gone():
                    break
                attachments.wait_ocr_change(0.4)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def start_searxng(self):
        """Warm SearXNG up without waiting for a search.

        The page calls this when a search-enabled mode is opened, so the first
        search usually finds it already running. It answers either way; the
        start happens here rather than in the request the page waits on.
        """
        try:
            import searxng_manager
            ok, why = searxng_manager.ensure(store.load_settings())
        except Exception as e:                  # never 500 on this
            return self._json(200, {"ok": False, "error": str(e)})
        self._json(200, {"ok": ok, "error": "" if ok else why})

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


# The last few hundred lines the page sent to the app log. In memory only, for
# the in-process test suites to read; nothing serves this over HTTP.
CLIENT_LOG: list[str] = []


def _remember_client_log(line: str) -> None:
    CLIENT_LOG.append(line)
    del CLIENT_LOG[:-300]


def export_payload() -> dict:
    """Every chat plus the name of its mode and folder, so an export stays
    readable and import can rebuild folders without ids."""
    modes = store.load_modes()
    names = {m["id"]: m.get("name", "") for m in modes}
    folders = {m["id"]: {f["id"]: f["name"] for f in m.get("folders", [])} for m in modes}
    chats = store.all_chats()
    for chat in chats.values():
        mid = chat.get("modeId", "")
        chat["modeName"] = names.get(mid, "")
        fid = chat.get("folderId")
        chat["folderName"] = folders.get(mid, {}).get(fid, "") if fid else ""
    return {
        "format": "lilchat",
        "version": 3,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        # Mode names and their folders, in the order they appear in the app,
        # with each folder's chat order, so an import rebuilds the sidebar
        # exactly as it was. (Version 2 exports listed folders as plain names;
        # the importer still accepts those.)
        "modes": [{"name": m.get("name", ""),
                   "folders": [{"name": f.get("name", ""),
                                "order": [cid for cid in f.get("order", [])
                                          if cid in chats]}
                               for f in m.get("folders", [])]}
                  for m in modes],
        "chats": chats,
    }


def upstream_message(raw: str) -> str:
    """Pull a human sentence out of whatever the provider returned."""
    text = (raw or "").strip()
    try:
        j = json.loads(text)
    except ValueError:
        return text[:300]
    if isinstance(j, dict):
        err = j.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("type") or ""
            return str(msg)[:300]
        if isinstance(err, str):
            return err[:300]
        for k in ("message", "detail", "error_description"):
            if isinstance(j.get(k), str) and j[k].strip():
                return j[k].strip()[:300]
    return text[:300]


def _get_json(url: str, headers: dict, timeout: float = 6.0):
    """GET + parse JSON. Returns (data, error_message)."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        return None, (upstream_message(body) or f"HTTP {e.code}")
    except Exception as e:
        return None, f"{url} unreachable: {e}"


def _ctx_int(v):
    """A context size that makes sense as tokens, or 0."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return 0
    return n if 1024 <= n <= 10_000_000 else 0


def _detect_context(base: str, headers: dict, rows: list) -> dict:
    """{model id: context window in tokens} from what the server reports.

    Checked, in order: the /v1/models rows themselves (vLLM says
    max_model_len; a few say context_length / context_window); LM Studio's
    /api/v0/models (max_context_length per model); llama.cpp's /props
    (default_generation_settings.n_ctx, the slot's running context, taken
    only when the server lists a single model). Most servers — mlx-lm among
    them — report nothing; then the mode's Context window field is left for
    the user to fill in.
    """
    out: dict[str, int] = {}
    for m in rows or []:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str):
            continue
        for key in ("max_model_len", "context_length", "context_window", "max_context_length"):
            n = _ctx_int(m.get(key))
            if n:
                out[m["id"]] = n
                break
    try:
        data, err = _get_json(base.rstrip("/") + "/api/v0/models", headers, timeout=3)
        if err is None and isinstance(data, dict):
            for m in data.get("data") or []:
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    n = _ctx_int(m.get("max_context_length"))
                    if n and m["id"] not in out:
                        out[m["id"]] = n
    except Exception:
        pass
    try:
        data, err = _get_json(base.rstrip("/") + "/props", headers, timeout=3)
        if err is None and isinstance(data, dict):
            gen = data.get("default_generation_settings")
            n = _ctx_int(gen.get("n_ctx")) if isinstance(gen, dict) else 0
            n = n or _ctx_int(data.get("n_ctx"))
            ids = [m.get("id") for m in rows or [] if isinstance(m, dict)]
            if n and len(ids) == 1 and ids[0] not in out:
                out[ids[0]] = n
    except Exception:
        pass
    return out


def models_for(provider: str) -> dict:
    """Model list straight from the provider, fetched with the server's key.

    Cached for a few seconds only so opening the dropdown twice is cheap;
    nothing runs in the background.
    """
    s = store.load_settings()
    if provider == "claude":
        key = s["apiKeys"].get("claude", "")
        if not key:
            return {"provider": provider, "models": [], "error": "No Claude API key saved."}
        base = ANTHROPIC_BASE
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif provider == "openai":
        key = s["apiKeys"].get("openai", "")
        if not key:
            return {"provider": provider, "models": [], "error": "No OpenAI API key saved."}
        base = OPENAI_BASE
        headers = {"Authorization": f"Bearer {key}"}
    else:
        key = ""
        base = s.get("llmBaseUrl", "")
        headers = {}
        if not base:
            return {"provider": provider, "models": [], "error": "No LLM server URL set."}

    cache_key = (provider, base, key)
    now = time.time()
    hit = _models_cache.get(cache_key)
    if hit and now - hit[0] < MODELS_TTL:
        return hit[1]

    data, err = _get_json(base.rstrip("/") + "/v1/models", headers)
    if err is not None:
        payload = {"provider": provider, "models": [], "error": err}
    else:
        rows = data.get("data") if isinstance(data, dict) else None
        models = [m.get("id") for m in (rows or [])
                  if isinstance(m, dict) and isinstance(m.get("id"), str)]
        # Some servers say which models take pictures (LM Studio: type "vlm",
        # vision: true, capabilities: [...]); most do not, and the page falls
        # back to judging by the model's name.
        sees: dict[str, bool] = {}
        for m in rows or []:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str):
                continue
            caps = m.get("capabilities")
            cap_list = [str(c).lower() for c in caps] if isinstance(caps, list) else []
            if (m.get("vision") is True or str(m.get("type") or "").lower() in ("vlm", "vision")
                    or any(c in ("vision", "image", "images", "image-input") for c in cap_list)):
                sees[m["id"]] = True
        payload = {
            "provider": provider,
            "models": models,
            "vision": sees,
            "context": _detect_context(base, headers, rows or []) if provider == "lan" else {},
            "error": "" if models else "The provider returned no models.",
        }
    _models_cache[cache_key] = (now, payload)
    return payload


# ── settings helpers ─────────────────────────────────────────────────────
APP_SOURCE_URL = "https://github.com/nickmimic/lilchat"
DEFAULT_VERSION = "0.3.0"
MIN_MACOS = "11.0"


def _info_plist_path():
    """The bundle's Info.plist when frozen, else None."""
    if not getattr(sys, "frozen", False):
        return None
    # .../lilchat.app/Contents/MacOS/lilchat -> .../lilchat.app/Contents/Info.plist
    cand = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "Info.plist")
    return cand if os.path.exists(cand) else None


def app_info() -> dict:
    """Version and identity, read from the bundle when there is one."""
    info = {
        "version": os.environ.get("LILCHAT_VERSION", DEFAULT_VERSION),
        "build": "",
        "bundleId": "",
        "arch": "arm64",
        "minMac": MIN_MACOS,
        "source": APP_SOURCE_URL,
        "license": "AGPL-3.0-or-later",
    }
    plist = _info_plist_path()
    if plist:
        try:
            import plistlib
            with open(plist, "rb") as fh:
                data = plistlib.load(fh)
            info["version"] = data.get("CFBundleShortVersionString") or info["version"]
            info["build"] = str(data.get("CFBundleVersion") or "")
            info["bundleId"] = data.get("CFBundleIdentifier") or ""
            info["minMac"] = data.get("LSMinimumSystemVersion") or info["minMac"]
        except Exception:
            pass
    info["search"] = searxng_manager.bundled_info()
    return info


def read_document(name: str):
    """LICENSE / THIRD_PARTY_NOTICES.txt, from the bundle or the repo."""
    for cand in (os.path.join(resource_path(""), name),
                 os.path.join(resource_path(""), "Resources", name),
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), name)):
        if os.path.isfile(cand):
            try:
                with open(cand, encoding="utf-8", errors="replace") as fh:
                    return fh.read()
            except OSError:
                return None
    return None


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
    out["apiKeys"] = {k: {"set": bool(keys.get(k))} for k in ("claude", "openai", "search")}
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
    # A development run keeps no daemon of its own: Ctrl+C or a plain SIGTERM
    # stops what we started, instead of leaving SearXNG behind.
    import atexit
    atexit.register(searxng_manager.stop)
    for _sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(_sig, lambda *_: sys.exit(0))
        except (ValueError, OSError):
            pass
    try:
        Server(("", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
