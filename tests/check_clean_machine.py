# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clean-machine checks on the built artifact, not on the source tree.

Run after ./build_app.sh (and ./release.sh for the disk image):

    .venv/bin/python tests/check_clean_machine.py

It answers, with real output:

  a. does the app work with an empty data dir and no system searxng on PATH,
     starting the bundled engine, answering a search, stopping it when idle and
     leaving nothing behind?
  b. does the bundle or the disk image contain any of the author's data,
     settings or keys?
  c. does a copy in /Applications launch and stream a reply?
"""
import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
APP = os.path.join(PROJECT, "dist", "lilchat.app")
BIN = os.path.join(APP, "Contents", "MacOS", "lilchat")
# The one place the version is written is proxy.py; follow it here too.
VERSION = re.search(r'DEFAULT_VERSION = "([^"]+)"',
                    open(os.path.join(PROJECT, "proxy.py"), encoding="utf-8").read()).group(1)
DMG = os.path.join(PROJECT, "dist", f"lilchat-{VERSION}-arm64.dmg")

PORT = 8889
STUB_PORT = 9995
SEARCH_PORT = 8891
FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name
          + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        FAILS.append(name)


STUB_MODELS = ["stub-one"]        # what the fake model server offers


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            body = json.dumps({"object": "list",
                               "data": [{"id": m, "object": "model"} for m in STUB_MODELS]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for word in ("Clean ", "machine ", "reply."):
                self.wfile.write(
                    f'data: {{"choices":[{{"delta":{{"content":"{word}"}}}}]}}\n\n'.encode())
                self.wfile.flush()
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":3}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


def port_open(port, timeout=1.0):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def wait_for(fn, seconds, step=0.3):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(step)
    return False


def api(path, method="GET", payload=None, port=PORT):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json", "X-Lilchat": "1"}, method=method)
    with urllib.request.urlopen(req, timeout=90 if "search" in path else 15) as r:
        return r.status, r.read().decode("utf-8", "replace")


def searxng_procs(binary_hint=""):
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    mine = []
    for line in out.splitlines():
        if "/searxng" in line and "searxng_manager" not in line and \
           ("Resources/searxng/searxng" in line or (binary_hint and binary_hint in line)):
            mine.append(line.strip())
    return mine


def secrets_scan(root):
    """Files that must never ship, strings that would reveal the author."""
    bad = []
    for base, dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, root)
            if name in ("settings.json", "secret_key") or "/chats/" in f"/{rel}":
                bad.append(f"file {rel}")
            if name.endswith(".json") and "lilchat" in rel and "searxng_build" not in rel \
               and "package" not in rel:
                # a stray data file (chat, index, settings) wrapped as JSON
                try:
                    with open(full, "rb") as fh:
                        head = fh.read(400)
                    if b'"messages"' in head or b'"llmBaseUrl"' in head:
                        bad.append(f"data {rel}")
                except OSError:
                    pass
            # Only text-ish files are read for the author's paths and keys.
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            if size > 4_000_000:
                continue
            try:
                with open(full, "rb") as fh:
                    blob = fh.read()
            except OSError:
                continue
            if b"/Users/useruser" in blob:
                bad.append(f"path {rel}")
            for pat in (b"sk-ant-api03-", b"sk-proj-", b"OPENAI_API_KEY=", b"ANTHROPIC_API_KEY="):
                if pat in blob:
                    bad.append(f"key {rel} ({pat.decode()})")
    return bad


def main() -> int:
    if not os.path.isfile(BIN):
        print(f"No built app at {APP}.")
        return 1
    if port_open(PORT):
        print(f"Port {PORT} is in use — quit the running lilchat first.")
        return 1

    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
    stub.daemon_threads = True
    threading.Thread(target=stub.serve_forever, daemon=True).start()

    root = tempfile.mkdtemp(prefix="lilchat-clean-")
    data, logs = os.path.join(root, "data"), os.path.join(root, "logs")
    os.makedirs(data)
    os.makedirs(logs)

    # A PATH with no ~/.local/bin and no Homebrew: no system searxng in reach.
    clean_path = "/usr/bin:/bin:/usr/sbin:/sbin"
    env = dict(os.environ)
    env.update({
        "LILCHAT_DATA_DIR": data,
        "LILCHAT_LOG_DIR": logs,
        "PATH": clean_path,
        "LILCHAT_SEARXNG_IDLE": "8",     # stop quickly so the idle path is visible
    })
    env.pop("LILCHAT_SEARXNG_BIN", None)

    proc = subprocess.Popen([BIN], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        # ── a. empty data dir, no system engine ───────────────────────────
        alive = wait_for(lambda: port_open(PORT), 60)
        check("a. the app starts with an empty data dir", alive)
        if not alive:
            return 1

        check("a. no search engine is running at launch", not port_open(SEARCH_PORT))
        check("a. the bundled engine is inside the app",
              os.path.isfile(os.path.join(APP, "Contents", "Resources", "searxng", "searxng")))

        api("/api/settings", "PUT", {"llmBaseUrl": f"http://127.0.0.1:{STUB_PORT}",
                                     "searxngUrl": f"http://127.0.0.1:{SEARCH_PORT}",
                                     "autoStartSearxng": True, "searchProvider": "none"})
        st, body = api("/api/settings")
        check("a. the app accepts a model and a search URL", st == 200 and str(SEARCH_PORT) in body)

        t0 = time.time()
        st, body = api("/search?q=capital+of+france")
        took = time.time() - t0
        ok_search = st == 200 and '"results"' in body
        check("a. the first search answers with the bundled engine", ok_search,
              f"HTTP {st}, {took:.1f}s: {body[:160]}")
        procs = searxng_procs()
        check("a. exactly one bundled engine is running", len(procs) == 1, str(procs)[:200])
        if procs:
            check("a. it is the engine inside the app", "Resources/searxng/searxng" in procs[0],
                  procs[0][:160])
        check("a. the first search was not absurdly slow", took < 40, f"{took:.1f}s")

        # idle stop: the timer is on the page side, the engine stops itself
        stopped = wait_for(lambda: not port_open(SEARCH_PORT, 0.3), 40)
        check("a. it stops itself when idle", stopped,
              f"still listening after 40 s: {searxng_procs()}")
        check("a. no engine process is left", not searxng_procs(), str(searxng_procs())[:200])

        # and comes back for the next search
        st, body = api("/search?q=who+wrote+hamlet")
        check("a. the next search restarts it", st == 200 and '"results"' in body,
              f"HTTP {st}: {body[:120]}")
    finally:
        pass          # the stub stays up for section c

    # ── c. a copy in /Applications ────────────────────────────────────────
    dest = "/Applications/lilchat.app"
    installed = False
    try:
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        shutil.copytree(APP, dest, symlinks=True)
        installed = True
        check("c. the app can be copied to /Applications", True)
    except OSError as e:
        print(f"      (could not copy to /Applications: {e})")

    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    check("a. quitting leaves no engine behind", not searxng_procs(), str(searxng_procs())[:200])

    # ── d. first run in the built app: what the page itself reported ──────
    # The page has no devtools inside the bundle; it writes its first paint and
    # its model check to the app log, and those lines are the evidence.
    def run_first(data_name, models, seconds=35, ui=None):
        d = os.path.join(root, data_name)
        lg = os.path.join(root, data_name + "-logs")
        os.makedirs(d, exist_ok=True)
        os.makedirs(lg, exist_ok=True)
        # Point the fresh install at the stub before launch: the page asks for
        # models as soon as it has painted. `ui` stands in for the one click a
        # test cannot make (leaving the guide for a mode without a model).
        seed = {"llmBaseUrl": f"http://127.0.0.1:{STUB_PORT}"}
        if ui:
            seed["ui"] = ui
        with open(os.path.join(d, "settings.json"), "w") as fh:
            json.dump(seed, fh)
        e = dict(env)
        e["LILCHAT_DATA_DIR"] = d
        e["LILCHAT_LOG_DIR"] = lg
        STUB_MODELS[:] = list(models)
        # The previous instance must be fully gone, or its listener answers
        # port_open while the new one fails to bind and exits.
        wait_for(lambda: not port_open(PORT, 0.3), 20)
        p = subprocess.Popen([BIN], env=e, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        logp = os.path.join(lg, "lilchat.log")
        text = [""]

        def read_log():
            try:
                with open(logp, encoding="utf-8", errors="ignore") as fh:
                    text[0] = fh.read()
            except OSError:
                return False
            return "client first-paint:" in text[0] and "client model-check:" in text[0]

        try:
            if not wait_for(lambda: port_open(PORT), 60):
                return None, None
            wait_for(read_log, seconds)
            st, body = api("/api/modes")
            return text[0], json.loads(body)
        finally:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            wait_for(lambda: not port_open(PORT, 0.3), 20)
            time.sleep(0.4)

    def log_payload(text, label):
        prefix = f"client {label}: "
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(prefix):
                try:
                    return json.loads(line[len(prefix):])
                except ValueError:
                    return line[len(prefix):]
        return None

    text1, modes1 = run_first("data-first", ["stub-one"])
    if text1 is None:
        check("d. the built app starts on a fresh install", False, "no answer on 8889")
    else:
        fp = log_payload(text1, "first-paint")
        print("      built app first paint:", json.dumps(fp)[:220])
        check("d. the built app starts on a fresh install", isinstance(fp, dict), str(fp)[:120])
        check("d. first paint opens the guide chat",
              isinstance(fp, dict) and fp.get("chat") == "start-chat", str(fp)[:160])
        check("d. the guide text is rendered on first paint",
              isinstance(fp, dict) and (fp.get("rows") or 0) >= 5
              and "Welcome to lilchat" in (fp.get("firstText") or ""), str(fp)[:200])
        check("d. no 'Set a model' banner on the guide", isinstance(fp, dict) and fp.get("banner") is False,
              str(fp)[:160])
        mc1 = [l for l in text1.splitlines() if l.startswith("client model-check:")]
        print("      model check:", (mc1 or [""])[0][:160])
        saved1 = {m["id"]: m.get("model", "") for m in (modes1 or {}).get("modes", [])}
        check("d. one model on the server is saved to the empty modes",
              saved1.get("casual") == "stub-one" and saved1.get("search") == "stub-one",
              str(saved1))
        check("d. Getting Started is left without a model", saved1.get("start") == "", str(saved1.get("start")))
        check("d. the page logged that it saved the single model",
              any("1 model detected" in l and "stub-one" in l for l in mc1), str(mc1)[:200])

    # Two models, opened straight into Casual (what one click on the mode does).
    text2, modes2 = run_first("data-two", ["qwen3-8b", "qwen3-32b"],
                              ui={"lastMode": "casual", "guideShown": True,
                                  "gettingStartedSeeded": True})
    if text2 is None:
        check("d. the built app starts with two models on offer", False, "no answer")
    else:
        fp2 = log_payload(text2, "first-paint")
        mc2 = [l for l in text2.splitlines() if l.startswith("client model-check:")]
        print("      model check (two):", (mc2 or [""])[0][:160])
        saved2 = {m["id"]: m.get("model", "") for m in (modes2 or {}).get("modes", [])}
        check("d. with two models nothing is saved without a choice",
              saved2.get("casual") == "" and saved2.get("search") == "", str(saved2))
        check("d. the banner asks for a model on first paint in Casual",
              isinstance(fp2, dict) and fp2.get("mode") == "casual" and fp2.get("banner") is True,
              str(fp2)[:200])
        check("d. the page logged that it offered the banner dropdown",
              any("2 models detected" in l and "banner dropdown for casual" in l for l in mc2),
              str(mc2)[:200])

    if installed:
        env2 = dict(env)
        env2["LILCHAT_DATA_DIR"] = os.path.join(root, "data2")
        env2["LILCHAT_LOG_DIR"] = os.path.join(root, "logs2")
        os.makedirs(env2["LILCHAT_DATA_DIR"], exist_ok=True)
        os.makedirs(env2["LILCHAT_LOG_DIR"], exist_ok=True)
        p2 = subprocess.Popen([os.path.join(dest, "Contents", "MacOS", "lilchat")],
                              env=env2, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            ok = wait_for(lambda: port_open(PORT), 60)
            check("c. the copy in /Applications starts", ok)
            if ok:
                # A fresh install knows nothing; point it at the stub model.
                api("/api/settings", "PUT", {"llmBaseUrl": f"http://127.0.0.1:{STUB_PORT}"})
                st, body = api("/api/about")
                check("c. the installed copy reports its identity",
                      f'"version": "{VERSION}"' in body and "com.nickmimic.lilchat" in body,
                      body[:160])
                payload = json.dumps({"model": "stub", "stream": True,
                                      "messages": [{"role": "user", "content": "hi"}]}).encode()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{PORT}/v1/chat/completions", data=payload,
                    headers={"Content-Type": "application/json", "X-Lilchat": "1"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=30) as r:
                    body = r.read().decode("utf-8", "replace")
                check("c. and streams a reply from /Applications",
                      "Clean " in body and "[DONE]" in body, body[:160])
                code = subprocess.run(["codesign", "--verify", "--deep", "--strict", dest],
                                      capture_output=True, text=True)
                check("c. the copy verifies", code.returncode == 0, code.stderr[:200])
        finally:
            p2.send_signal(signal.SIGTERM)
            try:
                p2.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p2.kill()

    # ── b. no data or secrets in the artifacts ────────────────────────────
    found = secrets_scan(APP)
    check("b. the app bundle carries no settings, chats, keys or author paths",
          not found, "; ".join(found[:6]))

    if os.path.isfile(DMG):
        mount = tempfile.mkdtemp(prefix="lilchat-dmgcheck-")
        att = subprocess.run(["hdiutil", "attach", DMG, "-nobrowse", "-readonly",
                              "-mountpoint", mount], capture_output=True, text=True)
        try:
            found_dmg = secrets_scan(mount) if att.returncode == 0 else ["could not mount"]
            check("b. the disk image carries none either", not found_dmg,
                  "; ".join(found_dmg[:6]))
        finally:
            subprocess.run(["hdiutil", "detach", mount], capture_output=True)
            try:
                os.rmdir(mount)
            except OSError:
                pass
    else:
        print(f"      (no {os.path.basename(DMG)}; disk-image scan skipped)")

    with open(os.path.join(APP, "Contents", "Info.plist"), "rb") as fh:
        plist = plistlib.load(fh)
    check("b. the bundle's identity is the published one",
          plist.get("CFBundleIdentifier") == "com.nickmimic.lilchat"
          and plist.get("CFBundleShortVersionString") == VERSION,
          f"{plist.get('CFBundleIdentifier')} {plist.get('CFBundleShortVersionString')}")

    stub.shutdown()
    shutil.rmtree(root, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
