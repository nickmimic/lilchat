# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 1 — the security invariants, as a script.

lilchat listens on every interface when LAN access is on, so these are the
promises that keep a random web page (or a DNS-rebinding trick) from reading
or writing your chats:

  * no CORS headers, so another origin cannot read responses at all
  * a foreign Host header is refused (DNS rebinding)
  * a cross-site Origin / Sec-Fetch-Site is refused (CSRF from a page you have open)
  * writes need the X-Lilchat header, which a plain form post cannot set
  * settings.json is 0600 and never hands keys to the page
"""
import json
import os
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import (FAILS, check, fresh_data, put, req, start_server,  # noqa: E402
                     summary)

PORT = 8891

data = fresh_data("lilchat-security")
server = start_server(PORT)

try:
    # ── no wildcard CORS, anywhere ────────────────────────────────────────
    for path in ("/", "/api/status", "/api/modes", "/api/settings"):
        st, body, hdrs = req(PORT, "GET", path)
        check(f"no Access-Control-Allow-Origin on {path}",
              "access-control-allow-origin" not in hdrs, str(hdrs))
    st, body, hdrs = req(PORT, "OPTIONS", "/api/modes",
                         headers={"Origin": "https://evil.example",
                                  "Access-Control-Request-Method": "PUT"})
    check("preflight answered without CORS headers",
          st == 204 and "access-control-allow-origin" not in hdrs, f"{st} {hdrs}")

    # ── foreign Host is refused (DNS rebinding) ───────────────────────────
    st, body, _ = req(PORT, "GET", "/api/modes", headers={"Host": "evil.example"})
    check("foreign Host -> 403", st == 403, f"{st} {body[:120]}")
    st, body, _ = req(PORT, "GET", "/", headers={"Host": "evil.example"})
    check("foreign Host on the page -> 403", st == 403, f"{st} {body[:120]}")
    st, body, _ = req(PORT, "GET", "/api/modes", headers={"Host": f"127.0.0.1:{PORT}"})
    check("localhost Host -> 200", st == 200, f"{st} {body[:120]}")

    # ── cross-site requests are refused (CSRF) ────────────────────────────
    st, body, _ = req(PORT, "GET", "/api/modes",
                      headers={"Origin": "https://evil.example"})
    check("foreign Origin -> 403", st == 403, f"{st} {body[:120]}")
    st, body, _ = req(PORT, "GET", "/api/modes",
                      headers={"Sec-Fetch-Site": "cross-site"})
    check("cross-site fetch -> 403", st == 403, f"{st} {body[:120]}")
    st, body, _ = req(PORT, "GET", "/api/modes",
                      headers={"Sec-Fetch-Site": "same-origin"})
    check("same-origin fetch -> 200", st == 200, f"{st} {body[:120]}")

    # ── writes need X-Lilchat ─────────────────────────────────────────────
    for method, path in (("PUT", "/api/settings"), ("PUT", "/api/modes"),
                         ("POST", "/api/getting-started"), ("POST", "/api/timing"),
                         ("DELETE", "/api/chats/abc")):
        st, body, _ = req(PORT, method, path, body={})
        check(f"{method} {path} without the header -> 403", st == 403, f"{st} {body[:120]}")
    st, body, _ = put(PORT, "/api/modes", {"modes": []})
    check("PUT /api/modes with the header is allowed", st in (200, 400), f"{st} {body[:120]}")

    # ── keys never reach the page ─────────────────────────────────────────
    st, body, _ = req(PORT, "GET", "/api/settings")
    s = json.loads(body)
    check("apiKeys are only set/unset flags",
          all(set(v) == {"set"} for v in s["apiKeys"].values()), str(s["apiKeys"]))
    check("no key text anywhere in the settings payload",
          "apiKey\"" not in body and "sk-" not in body, body[:200])
    check("loopback may edit keys", s.get("canEditKeys") is True, str(s.get("canEditKeys")))

    # ── settings.json is private ──────────────────────────────────────────
    path = os.path.join(data, "settings.json")
    mode = stat.S_IMODE(os.stat(path).st_mode)
    check("settings.json is 0600", mode == 0o600, oct(mode))
    check("data dir is not world-readable",
          not (os.stat(data).st_mode & stat.S_IROTH), oct(os.stat(data).st_mode))

    # ── the guard also covers /fetch and /search ──────────────────────────
    st, body, _ = req(PORT, "GET", "/fetch?url=http://example.com/",
                      headers={"Host": "evil.example"})
    check("foreign Host on /fetch -> 403", st == 403, f"{st} {body[:100]}")
    st, body, _ = req(PORT, "GET", "/search?q=hi", headers={"Sec-Fetch-Site": "cross-site"})
    check("cross-site /search -> 403", st == 403, f"{st} {body[:100]}")
finally:
    server.shutdown()

sys.exit(summary())
