# SPDX-License-Identifier: AGPL-3.0-or-later
"""Requests must not wait on DNS, a sleeping model, or a stuck search.

Your log showed /api/settings, /api/chats/<id> and /search taking five seconds
at once. The cause was getaddrinfo() of the machine's own hostname running
inside the request guard: with a slow resolver every request paid for it.
These tests pin that down by making DNS deliberately awful while talking to the
server over a raw socket, so the client's own resolver is not part of the
measurement.
"""
import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8901
SEARX_BLACKHOLE = 9902
# This VM's NAT accepts a TCP connect to almost anything, so "unreachable" is
# simulated with a listening socket that never answers plus a closed port.
UNROUTABLE_LLM = "http://127.0.0.1:9903"      # nothing listens here

fresh_data("lilchat-latency")

import store  # noqa: E402


def raw_get(path, timeout=15):
    """GET over a plain socket: no DNS on the client side, no http.client."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(("127.0.0.1", PORT))
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\n"
                  "Connection: close\r\n\r\n").encode())
    data = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    sock.close()
    head, _, body = data.partition(b"\r\n\r\n")
    try:
        status = int(head.split(b" ")[1])
    except (IndexError, ValueError):
        status = 0
    return status, body.decode("utf-8", "replace")


# A SearXNG that accepts the connection and never answers: a search will sit in
# its read timeout, which is the situation that must not starve other requests.
hole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
hole.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
hole.bind(("127.0.0.1", SEARX_BLACKHOLE))
hole.listen(20)
held = []


def accept_forever():
    while True:
        try:
            conn, _ = hole.accept()
            held.append(conn)
        except OSError:
            return


threading.Thread(target=accept_forever, daemon=True).start()

s = store.load_settings()
s["llmBaseUrl"] = UNROUTABLE_LLM
s["searxngUrl"] = f"http://127.0.0.1:{SEARX_BLACKHOLE}"
s["autoStartSearxng"] = False                  # do not try to replace the hole
store.save_settings(s)

server = start_server(PORT)

try:
    # ── DNS: a hanging resolver must not slow a single request ────────────
    real_getaddrinfo = socket.getaddrinfo

    def hanging_getaddrinfo(*a, **kw):
        time.sleep(5.0)
        return real_getaddrinfo(*a, **kw)

    socket.getaddrinfo = hanging_getaddrinfo
    try:
        for path in ("/api/settings", "/api/modes", "/api/chats"):
            t0 = time.time()
            status, body = raw_get(path)
            took = time.time() - t0
            check(f"{path} ignores a slow resolver", status == 200 and took < 0.5,
                  f"{status} {took:.2f}s")
    finally:
        socket.getaddrinfo = real_getaddrinfo

    # ── an unreachable model must not stall anything else ─────────────────
    probes = [threading.Thread(target=lambda: raw_get("/api/status"), daemon=True)
              for _ in range(4)]
    for t in probes:
        t.start()
    time.sleep(0.05)

    t0 = time.time()
    status, _ = raw_get("/api/settings")
    took = time.time() - t0
    check("settings answers while status probes run", status == 200, str(status))
    check("settings stays fast", took < 0.5, f"{took:.2f}s")

    t0 = time.time()
    status, body = raw_get("/api/status")
    status_took = time.time() - t0
    check("status is bounded by its own timeout", status == 200 and status_took < 3.0,
          f"{status_took:.2f}s")
    payload = json.loads(body)
    check("status reports a closed model port as unreachable", payload["llm"] is False,
          str(payload)[:160])
    check("status shape holds up", {"llm", "searxng", "searchBackend"} <= set(payload),
          str(payload)[:160])

    # ── a stuck search must not starve the chat list ──────────────────────
    search = threading.Thread(target=lambda: raw_get("/search?q=test", timeout=30),
                              daemon=True)
    search.start()
    time.sleep(0.3)
    t0 = time.time()
    status, _ = raw_get("/api/chats")
    took = time.time() - t0
    check("chat list is fast while a search is stuck", status == 200 and took < 0.5,
          f"{took:.2f}s")
finally:
    server.shutdown()
    # Closing the black hole unblocks the stuck search, so its thread finishes
    # before the interpreter does: a daemon thread printing during shutdown
    # aborts the process ("could not acquire lock for <stdout>").
    hole.close()
    for c in held:
        try:
            c.close()
        except OSError:
            pass
    try:
        search.join(timeout=5)
    except NameError:
        pass

sys.exit(summary())
