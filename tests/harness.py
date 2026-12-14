# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared bits for the lilchat test suites.

Every suite runs the real server in-process against a throwaway data dir, so
nothing here touches ~/Library/Application Support/lilchat.
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

FAILS = []


REAL_DATA = os.path.expanduser("~/Library/Application Support/lilchat")


def fresh_data(prefix="lilchat-test"):
    """A private data dir. Every suite runs against one of these and nothing
    else: no test may read or write ~/Library/Application Support/lilchat."""
    root = tempfile.mkdtemp(prefix=prefix + "-")
    data = os.path.join(root, "data")
    os.makedirs(data, exist_ok=True)
    if os.path.abspath(data).startswith(REAL_DATA):
        raise SystemExit("refusing to run a test against the real data dir")
    os.environ["LILCHAT_DATA_DIR"] = data
    os.environ["LILCHAT_LOG_DIR"] = os.path.join(root, "logs")
    os.makedirs(os.environ["LILCHAT_LOG_DIR"], exist_ok=True)
    return data


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name
          + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        FAILS.append(name)


def summary() -> int:
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


def start_server(port):
    """The real proxy, on a test port, in a background thread."""
    import proxy
    import store
    store.ensure_layout()          # as app.py does at launch
    server = proxy.Server(("127.0.0.1", port), proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def req(port, method, path, body=None, headers=None, timeout=20):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    text = r.read().decode("utf-8", "replace")
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    return r.status, text, hdrs


def put(port, path, body=None, headers=None):
    """A guarded write (adds the header the server requires)."""
    h = {"X-Lilchat": "1"}
    h.update(headers or {})
    return req(port, "PUT", path, body=body, headers=h)


def post(port, path, body=None, headers=None):
    h = {"X-Lilchat": "1"}
    h.update(headers or {})
    return req(port, "POST", path, body=body, headers=h)


def delete(port, path, body=None, headers=None):
    h = {"X-Lilchat": "1"}
    h.update(headers or {})
    return req(port, "DELETE", path, body=body, headers=h)


def purge(root):
    shutil.rmtree(root, ignore_errors=True)
