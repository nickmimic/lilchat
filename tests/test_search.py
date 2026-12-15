# SPDX-License-Identifier: AGPL-3.0-or-later
"""Section 1 server tests: search pipeline, provider fallbacks, folders.

Runs the real proxy in-process against a stub that plays SearXNG, Brave,
Tavily and Serper, so the exact outgoing request (path, params, headers,
body) and the normalized response can both be asserted.
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
SCRATCH = os.path.join(tempfile.mkdtemp(prefix="lilchat-test-"), 'lilchat-p3')
DATA = os.path.join(SCRATCH, "data")

shutil.rmtree(SCRATCH, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["LILCHAT_DATA_DIR"] = DATA
os.environ["LILCHAT_LOG_DIR"] = os.path.join(SCRATCH, "logs")
sys.path.insert(0, PROJECT)

import proxy          # noqa: E402
import store          # noqa: E402
import searxng_manager  # noqa: E402  (only for the SearXNG config writer)

APP_PORT = 8898
STUB_PORT = 9998
FAILS = []
SEEN = []
FRESH_ZERO = [False]        # when True the stub returns nothing for a time-limited ask


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        FAILS.append(name)


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, method, body=""):
        path, _, query = self.path.partition("?")
        SEEN.append({"method": method, "path": path, "query": query,
                     "headers": {k.lower(): v for k, v in self.headers.items()},
                     "body": body})
        return path, query

    def do_GET(self):
        path, query = self._record("GET")
        q = query.lower()

        if path == "/searx/search":
            if "searxfail" in q:
                return self._json(503, {"error": "searxng exploded"})
            if FRESH_ZERO[0] and "time_range=" in query:
                return self._json(200, {"results": []})
            return self._json(200, {"results": [
                {"title": "SearX result one", "url": "https://example.org/a", "content": "alpha"},
                {"title": "SearX result two", "url": "https://example.org/b", "content": "beta"},
            ]})

        if path == "/searx2/search":
            return self._json(200, {"results": [
                {"title": "Inflation explained simply", "url": "https://inflationtheguide.com/stale", "content": "stale numbers"},
                {"title": "Consumer Price Index - BLS", "url": "https://www.bls.gov/cpi/", "content": "official"},
                {"title": "US inflation eases", "url": "https://www.reuters.com/markets/us", "content": "wire"},
                {"title": "Random blog", "url": "https://randomblog.example/y", "content": "blog"},
            ]})

        if path == "/brave/res/v1/web/search":
            if self.headers.get("X-Subscription-Token") != "brave-key":
                return self._json(401, {"error": {"message": "invalid brave key"}})
            if "bravefail" in q:
                return self._json(500, {"error": {"message": "brave is down"}})
            if FRESH_ZERO[0] and "freshness=" in query:
                return self._json(200, {"web": {"results": []}})
            return self._json(200, {"web": {"results": [
                {"title": "Brave result", "url": "https://brave.example/1", "description": "brave body"},
            ]}})

        return self._json(404, {"error": "no route"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode()
        path, query = self._record("POST", body)

        if path == "/tavily/search":
            if "fail" in body.lower():
                return self._json(500, {"detail": "tavily down"})
            return self._json(200, {"results": [
                {"title": "Tavily result", "url": "https://tavily.example/1", "content": "tavily body"},
            ]})

        if path == "/serper/search":
            if self.headers.get("X-API-KEY") != "serper-key":
                return self._json(403, {"message": "bad serper key"})
            return self._json(200, {"organic": [
                {"title": "Serper result", "link": "https://serper.example/1", "snippet": "serper body"},
            ]})

        return self._json(404, {"error": "no route"})

    def log_message(self, *a):
        pass


def req(method, path, body=None, headers=None, port=APP_PORT, timeout=20):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    payload = r.read()
    c.close()
    return r.status, payload


def configure(**kw):
    s = store.load_settings()
    s.update(kw)
    return store.save_settings(s)


def main():
    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{STUB_PORT}"

    proxy.BRAVE_BASE = base + "/brave"
    proxy.TAVILY_BASE = base + "/tavily"
    proxy.SERPER_BASE = base + "/serper"

    store.ensure_layout()
    configure(searxngUrl=base + "/searx", searchProvider="none",
              searchRegion="en-US", apiKeys={"claude": "", "openai": "", "search": ""})

    server = proxy.Server(("127.0.0.1", APP_PORT), proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)

    try:
        # ── SearXNG path: language forwarded, shape normalized ──────────
        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi&lang=en-GB")
        data = json.loads(body)
        hit = next(r for r in SEEN if r["path"] == "/searx/search")
        check("search returns 200", st == 200, str(st))
        check("search forwards the region as language",
              "language=en-GB" in hit["query"], hit["query"])
        check("search asks for json", "format=json" in hit["query"], hit["query"])
        check("search tags the backend", data.get("backend") == "searxng", body[:200])
        first = data["results"][0]
        check("search normalizes results",
              (first["title"], first["url"], first["content"])
              == ("SearX result one", "https://example.org/a", "alpha"), str(first))
        check("search marks a plain domain as not authoritative",
              first["auth"] is False, str(first.get("auth")))

        # ── keyed provider first, SearXNG untouched ─────────────────────
        configure(searchProvider="brave", apiKeys={"claude": "", "openai": "",
                                                   "search": "brave-key"},
                  searchRegion="en-US")
        SEEN.clear()
        st, body = req("GET", "/search?q=macos")
        data = json.loads(body)
        brave = next((r for r in SEEN if r["path"].startswith("/brave/")), None)
        check("brave answers first", st == 200 and data["backend"] == "brave", body[:200])
        check("brave not asked to fall back", data.get("fallback") is False, str(data.get("fallback")))
        check("brave gets country and language",
              brave and "country=US" in brave["query"] and "search_lang=en" in brave["query"],
              brave and brave["query"])
        check("brave sends its key header",
              brave and brave["headers"].get("x-subscription-token") == "brave-key")
        check("brave result shape normalized",
              (data["results"][0]["title"], data["results"][0]["url"],
               data["results"][0]["content"])
              == ("Brave result", "https://brave.example/1", "brave body"),
              str(data["results"][0]))
        check("searxng not called when brave works",
              not any(r["path"] == "/searx/search" for r in SEEN), str(len(SEEN)))

        # ── provider fails -> SearXNG fallback ──────────────────────────
        SEEN.clear()
        st, body = req("GET", "/search?q=macos%20bravefail")
        data = json.loads(body)
        check("fallback still answers", st == 200, str(st))
        check("fallback reports searxng", data.get("backend") == "searxng", body[:200])
        check("fallback flag set", data.get("fallback") is True, str(data.get("fallback")))

        # ── provider key rejected -> fallback, not an error page ────────
        configure(apiKeys={"claude": "", "openai": "", "search": "wrong-key"})
        st, body = req("GET", "/search?q=macos")
        data = json.loads(body)
        check("bad key falls back to searxng", st == 200 and data["backend"] == "searxng", body[:160])

        # ── nothing usable -> 502 with both reasons ─────────────────────
        configure(searxngUrl="http://127.0.0.1:9",
                  apiKeys={"claude": "", "openai": "", "search": "wrong-key"})
        st, body = req("GET", "/search?q=macos")
        msg = body.decode()
        check("no backend means 502", st == 502, str(st))
        check("error names both attempts", "brave" in msg and "SearXNG" in msg, msg[:200])

        # ── Tavily and Serper request shapes ────────────────────────────
        configure(searxngUrl=base + "/searx", searchProvider="tavily",
                  apiKeys={"claude": "", "openai": "", "search": "tvly-key"})
        SEEN.clear()
        st, body = req("GET", "/search?q=macos")
        data = json.loads(body)
        tav = next((r for r in SEEN if r["path"] == "/tavily/search"), None)
        sent = json.loads(tav["body"]) if tav else {}
        check("tavily called with its key in the body",
              sent.get("api_key") == "tvly-key" and sent.get("query") == "macos", str(sent)[:200])
        check("tavily normalized", data["results"][0]["url"] == "https://tavily.example/1", body[:160])

        configure(searchProvider="serper",
                  apiKeys={"claude": "", "openai": "", "search": "serper-key"})
        SEEN.clear()
        st, body = req("GET", "/search?q=macos")
        data = json.loads(body)
        ser = next((r for r in SEEN if r["path"] == "/serper/search"), None)
        sent = json.loads(ser["body"]) if ser else {}
        check("serper sends X-API-KEY",
              ser and ser["headers"].get("x-api-key") == "serper-key")
        check("serper sends gl/hl",
              sent.get("gl") == "us" and sent.get("hl") == "en", str(sent))
        check("serper normalized",
              (data["results"][0]["title"], data["results"][0]["url"],
               data["results"][0]["content"])
              == ("Serper result", "https://serper.example/1", "serper body"),
              str(data["results"][0]))

        # ── search test endpoint ────────────────────────────────────────
        configure(searchProvider="none", searxngUrl=base + "/searx")
        st, body = req("GET", "/api/search-test?q=macos")
        t = json.loads(body)
        check("search test reports ok", st == 200 and t["ok"] is True, body[:200])
        check("search test names the backend", t["backend"] == "searxng", str(t["backend"]))
        check("search test counts results", t["count"] == 2, str(t["count"]))
        check("search test shows a first title", t["first"] == "SearX result one", str(t["first"]))
        configure(searxngUrl="http://127.0.0.1:9")
        st, body = req("GET", "/api/search-test?q=macos")
        t = json.loads(body)
        check("search test reports failure without 500",
              st == 200 and t["ok"] is False and t["error"], body[:200])

        # ── authoritative domains are ranked first ─────────────────────
        configure(searxngUrl=base + "/searx2", searchProvider="none",
                  apiKeys={"claude": "", "openai": "", "search": ""})
        st, body = req("GET", "/search?q=us+cpi")
        ranked = json.loads(body)["results"]
        check("official domain sorted first", ranked[0]["url"].startswith("https://www.bls.gov/"),
              str([r["url"] for r in ranked]))
        check("wire service second", ranked[1]["url"].startswith("https://www.reuters.com/"),
              str([r["url"] for r in ranked]))
        # Two authoritative results exist, so the model gets only those: a blog
        # repeating last quarter's numbers is worse than no result at all.
        check("blogs dropped when two official results exist", len(ranked) == 2,
              str([r["url"] for r in ranked]))
        check("no blog in the payload",
              all("bls.gov" in r["url"] or "reuters.com" in r["url"] for r in ranked),
              str([r["url"] for r in ranked]))
        check("auth flag set for .gov", ranked[0].get("auth") is True, str(ranked[0]))
        check("auth flag set for reuters", ranked[1].get("auth") is True, str(ranked[1]))
        check("authoritative land in the 3 sent to the model",
              sum(1 for r in ranked[:3] if r.get("auth")) == 2, str(ranked[:3]))

        # ── at most two results from one domain ────────────────────────
        st, body = req("GET", "/search?q=us+cpi")
        hosts = [proxy.host_of_url(r["url"]) for r in json.loads(body)["results"]]
        check("no more than two per domain in what is sent",
              all(hosts.count(h) <= 2 for h in set(hosts)), str(hosts))
        check("the third slot goes to another domain",
              len(set(hosts[:3])) >= 2, str(hosts[:3]))
        configure(searxngUrl=base + "/searx")

        # ── settings: region, provider, masked key ──────────────────────
        configure(searchProvider="none", searxngUrl=base + "/searx",
                  apiKeys={"claude": "", "openai": "", "search": ""})
        st, body = req("GET", "/api/settings")
        s = json.loads(body)
        check("search key masked", s["apiKeys"]["search"] == {"set": False}, str(s["apiKeys"]))
        check("region exposed", "searchRegion" in s, str(s.get("searchRegion")))
        st, body = req("PUT", "/api/settings", {"searchRegion": "de-DE"},
                       headers={"X-Lilchat": "1"})
        check("region saved", json.loads(body)["searchRegion"] == "de-DE", body[:160])
        st, body = req("PUT", "/api/settings", {"searchRegion": "xx-XX"},
                       headers={"X-Lilchat": "1"})
        check("bogus region refused", st == 400, str(st))
        st, body = req("PUT", "/api/settings", {"searchProvider": "askjeeves"},
                       headers={"X-Lilchat": "1"})
        check("bogus provider refused", st == 400, str(st))
        st, body = req("PUT", "/api/settings", {"apiKeys": {"search": "tvly-secret"}},
                       headers={"X-Lilchat": "1"})
        check("search key stored but not returned",
              json.loads(body)["apiKeys"]["search"] == {"set": True}, body[:160])
        raw = open(store.settings_path()).read()
        check("search key on disk", "tvly-secret" in raw)
        check("settings file stays 0600",
              oct(os.stat(store.settings_path()).st_mode & 0o777) == "0o600",
              oct(os.stat(store.settings_path()).st_mode & 0o777))
        check("search key never sent to the page", "tvly-secret" not in body.decode())

        # ── folders ─────────────────────────────────────────────────────
        modes = store.load_modes()
        mid = modes[0]["id"]
        modes[0]["folders"] = [
            {"id": "fold1", "name": "Work", "open": True},
            {"id": "fold2", "name": "Later", "open": False},
        ]
        st, body = req("PUT", "/api/modes", {"modes": modes}, headers={"X-Lilchat": "1"})
        saved = json.loads(body)["modes"][0]["folders"]
        check("folders saved", [f["name"] for f in saved] == ["Work", "Later"], body[:200])
        check("folder open state kept", saved[1]["open"] is False, str(saved[1]))

        st, body = req("PUT", f"/api/chats/fchat", {"title": "Filed", "modeId": mid,
                                                    "folderId": "fold1",
                                                    "messages": [{"role": "user", "content": "x"}]},
                       headers={"X-Lilchat": "1"})
        check("chat keeps its folder", json.loads(body)["chat"]["folderId"] == "fold1", body[:200])
        st, body = req("GET", "/api/chats")
        entry = next(e for e in json.loads(body)["chats"] if e["id"] == "fchat")
        check("index exposes folderId", entry.get("folderId") == "fold1", str(entry))

        st, body = req("GET", "/api/export")
        exp = json.loads(body)["chats"]["fchat"]
        check("export names the folder", exp.get("folderName") == "Work", str(exp.get("folderName")))
        check("export keeps the mode name", exp.get("modeName") == modes[0]["name"])

        st, body = req("DELETE", f"/api/folders/{mid}/fold1", {}, headers={"X-Lilchat": "1"})
        check("folder deleted", st == 200, body[:120])
        modes = store.load_modes()
        check("folder gone from the mode", [f["id"] for f in modes[0]["folders"]] == ["fold2"],
              str(modes[0]["folders"]))
        chat = store.get_chat("fchat")
        check("chat survives its folder", chat is not None, "chat vanished")
        check("chat folder cleared", "folderId" not in chat, str(chat.get("folderId")))
        st, body = req("DELETE", f"/api/folders/{mid}/nope", {}, headers={"X-Lilchat": "1"})
        check("unknown folder refused", st == 400, str(st))

        st, body = req("PUT", "/api/chats/bad-folder", {"title": "x", "modeId": mid,
                                                        "folderId": "nope",
                                                        "messages": []},
                       headers={"X-Lilchat": "1"})
        check("unusable folderId dropped",
              "folderId" not in json.loads(body)["chat"], body[:160])

        # ── freshness: past month for news-style queries ────────────────
        configure(searxngUrl=base + "/searx", searchProvider="none",
                  searchRegion="en-US")
        FRESH_ZERO[0] = False

        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi&fresh=1")
        data = json.loads(body)
        hit = next(r for r in SEEN if r["path"] == "/searx/search")
        check("a fresh search asks SearXNG for the past month",
              "time_range=month" in hit["query"], hit["query"])
        check("the reply says the window was applied", data.get("timeRange") == "month",
              str(data.get("timeRange")))

        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi")
        hit = next(r for r in SEEN if r["path"] == "/searx/search")
        check("an ordinary search sends no time limit", "time_range" not in hit["query"], hit["query"])
        check("and reports no window", json.loads(body).get("timeRange") == "", body[:160])

        # nothing in the past month -> asked again without the limit, once
        FRESH_ZERO[0] = True
        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi&fresh=1")
        data = json.loads(body)
        hits = [r for r in SEEN if r["path"] == "/searx/search"]
        check("an empty fresh search is retried without the limit",
              st == 200 and len(hits) == 2 and "time_range=month" in hits[0]["query"]
              and "time_range" not in hits[1]["query"], str([h["query"] for h in hits]))
        check("the retry answers with results and no window claim",
              bool(data.get("results")) and data.get("timeRange") == "", body[:200])
        FRESH_ZERO[0] = False

        # each keyed provider gets its documented freshness parameter
        configure(searchProvider="brave", apiKeys={"claude": "", "openai": "", "search": "brave-key"})
        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi&fresh=1")
        brave = next(r for r in SEEN if r["path"].startswith("/brave/"))
        check("brave gets freshness=pm", "freshness=pm" in brave["query"], brave["query"])
        check("brave reply claims the past month", json.loads(body).get("timeRange") == "month")

        FRESH_ZERO[0] = True
        SEEN.clear()
        st, body = req("GET", "/search?q=us%20cpi&fresh=1")
        brave_hits = [r for r in SEEN if r["path"].startswith("/brave/")]
        check("brave empty fresh search retried unfiltered",
              len(brave_hits) == 2 and "freshness=pm" in brave_hits[0]["query"]
              and "freshness" not in brave_hits[1]["query"], str([h["query"] for h in brave_hits]))
        FRESH_ZERO[0] = False

        configure(searchProvider="tavily", apiKeys={"claude": "", "openai": "", "search": "tvly-secret"})
        SEEN.clear()
        req("GET", "/search?q=us%20cpi&fresh=1")
        tv = next(r for r in SEEN if r["path"] == "/tavily/search")
        check("tavily gets time_range=month", json.loads(tv["body"]).get("time_range") == "month",
              tv["body"][:160])

        configure(searchProvider="serper", apiKeys={"claude": "", "openai": "", "search": "serper-key"})
        SEEN.clear()
        req("GET", "/search?q=us%20cpi&fresh=1")
        sp = next(r for r in SEEN if r["path"] == "/serper/search")
        check("serper gets tbs=qdr:m", json.loads(sp["body"]).get("tbs") == "qdr:m", sp["body"][:160])

        SEEN.clear()
        req("GET", "/search?q=us%20cpi")
        sp = next(r for r in SEEN if r["path"] == "/serper/search")
        check("serper sends no tbs on an ordinary search", "tbs" not in json.loads(sp["body"]),
              sp["body"][:160])

        # /api/search-test passes the flag through as well
        configure(searchProvider="none")
        st, body = req("GET", "/api/search-test?q=us%20cpi&fresh=1")
        d = json.loads(body)
        check("search-test reports the window it used", d.get("ok") is True and d.get("timeRange") == "month",
              body[:200])

        # ── SearXNG config writer ───────────────────────────────────────
        conf = searxng_manager.ensure_searxng_settings("http://127.0.0.1:8888")
        text = open(conf).read()
        check("searxng config written", os.path.exists(conf))
        check("engine list is the tested one",
              all(f"- {e}" in text for e in
                  ("duckduckgo", "google", "yahoo", "google cse", "bing", "wikipedia")), text[:300])
        check("engines explicitly enabled", text.count("disabled: false") == 6, str(text.count("disabled: false")))
        check("json format on", "    - json" in text)
        check("bound to loopback", 'bind_address: "127.0.0.1"' in text)
        check("right port", "  port: 8888" in text)
        secret = [ln for ln in text.splitlines() if "secret_key" in ln][0].split('"')[1]
        check("secret generated", len(secret) >= 64, str(len(secret)))
        check("contact url set", "contact_url:" in text)
        again = searxng_manager.ensure_searxng_settings("http://127.0.0.1:8888")
        check("secret stable across launches", open(again).read() == text)
        secret_path = os.path.join(DATA, "searxng", "secret_key")
        check("secret file is 0600",
              oct(os.stat(secret_path).st_mode & 0o777) == "0o600",
              oct(os.stat(secret_path).st_mode & 0o777))

    finally:
        server.shutdown()
        stub.shutdown()

    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
