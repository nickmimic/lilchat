# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lazy SearXNG: nothing at launch, start on first search, stop when idle.

Runs the real manager and the real proxy against a fake `searxng` executable,
so no network, no real engine and no ten-second boot are involved.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, req, start_server, summary  # noqa: E402

PORT = 8893
SEARX_PORT = 8897
WRAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_searxng.py")

fresh_data("lilchat-lazy")

# The manager finds `searxng` on PATH; point it at the fake so the real one is
# never touched.
import searxng_manager  # noqa: E402  (after the data dir exists)

import tempfile
win_dir = tempfile.mkdtemp(prefix="lilchat-fakebin-")   # thrown away with the OS temp dir
wrapper = os.path.join(win_dir, "searxng")
with open(wrapper, "w", encoding="utf-8") as f:
    f.write(f'#!/bin/sh\nexec "{sys.executable}" "{WRAP}"\n')
os.chmod(wrapper, 0o755)
searxng_manager.SEARXNG_DIRS = (win_dir,)
os.environ["PATH"] = win_dir + os.pathsep + os.environ.get("PATH", "")
os.environ["FAKE_SEARX_PORT"] = str(SEARX_PORT)
# A built tree in dist/ would win over PATH: pin the fake explicitly.
os.environ["LILCHAT_SEARXNG_BIN"] = wrapper

import store  # noqa: E402
import proxy  # noqa: E402

s = store.load_settings()
s["searxngUrl"] = f"http://127.0.0.1:{SEARX_PORT}"
s["autoStartSearxng"] = True
s["searchProvider"] = "none"
store.save_settings(s)

server = start_server(PORT)
try:
    # ── nothing runs at launch ────────────────────────────────────────────
    check("no SearXNG at launch", not proxy.port_open(f"http://127.0.0.1:{SEARX_PORT}", 0.3))
    check("manager owns nothing at launch", searxng_manager.is_running() is False)
    st, body, _ = req(PORT, "GET", "/api/status")
    check("status says search is not ready yet", '"searxng": false' in body, body[:120])

    # ── the first search starts it ────────────────────────────────────────
    t0 = time.time()
    st, body, _ = req(PORT, "GET", "/search?q=us+cpi")
    took = time.time() - t0
    check("first search answers", st == 200 and "Fake result one" in body, body[:160])
    check("first search started SearXNG", searxng_manager.is_running() is True)
    check("search returned in reasonable time", took < 15, f"{took:.1f}s")

    # ── a running instance is reused ──────────────────────────────────────
    started_once = searxng_manager._proc.pid
    st, body, _ = req(PORT, "GET", "/search?q=again")
    check("second search reuses the same process",
          st == 200 and searxng_manager._proc.pid == started_once, body[:100])

    # ── idle stop (IDLE_SECONDS shortened for the test) ───────────────────
    searxng_manager.IDLE_SECONDS = 1
    searxng_manager.touch()                    # re-arm with the short value
    time.sleep(3.0)
    check("idle SearXNG stopped itself", searxng_manager.is_running() is False)
    check("its port is free again",
          not proxy.port_open(f"http://127.0.0.1:{SEARX_PORT}", 0.3))
    check("a stopped engine restarts on the next search",
          req(PORT, "GET", "/search?q=third")[0] == 200 and searxng_manager.is_running())

    # ── warming endpoint ──────────────────────────────────────────────────
    searxng_manager.stop()
    time.sleep(0.3)
    st, body, _ = req(PORT, "POST", "/api/searxng-start", body={}, headers={"X-Lilchat": "1"})
    check("warm endpoint starts it", st == 200 and '"ok": true' in body, body[:120])
    check("warm endpoint leaves it running", searxng_manager.is_running() is True)

    # ── quit stops what we started, and only that ─────────────────────────
    pid = searxng_manager._proc.pid
    searxng_manager.stop()
    time.sleep(0.5)
    check("stop() leaves no process",
          not proxy.port_open(f"http://127.0.0.1:{SEARX_PORT}", 0.3))
    check("stop() is safe to call twice", searxng_manager.stop() is None and True)

    # someone else's engine (a dev override) is never killed
    import subprocess
    other = subprocess.Popen([sys.executable, WRAP], env={**os.environ,
                                                          "FAKE_SEARX_PORT": str(SEARX_PORT)},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    for _ in range(20):
        if proxy.port_open(f"http://127.0.0.1:{SEARX_PORT}", 0.3):
            break
        time.sleep(0.2)
    st, body, _ = req(PORT, "GET", "/search?q=borrowed")
    check("a running engine is used as-is", st == 200, body[:100])
    check("manager did not adopt it", searxng_manager.is_running() is False)
    searxng_manager.stop()
    time.sleep(0.3)
    check("stop() left someone else's engine alone",
          proxy.port_open(f"http://127.0.0.1:{SEARX_PORT}", 0.3))
    other.terminate()
finally:
    searxng_manager.stop()
    server.shutdown()

sys.exit(summary())
