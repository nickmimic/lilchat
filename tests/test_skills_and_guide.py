# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 3 server tests: skills storage, Getting Started seeding and restore."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
SCRATCH = os.path.join(tempfile.mkdtemp(prefix="lilchat-test-"), 'lilchat-p4')
DATA = os.path.join(SCRATCH, "data")

shutil.rmtree(SCRATCH, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["LILCHAT_DATA_DIR"] = DATA
os.environ["LILCHAT_LOG_DIR"] = os.path.join(SCRATCH, "logs")
sys.path.insert(0, PROJECT)

import proxy          # noqa: E402
import store          # noqa: E402

APP_PORT = 8894
FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        FAILS.append(name)


def req(method, path, body=None, headers=None, timeout=20):
    c = http.client.HTTPConnection("127.0.0.1", APP_PORT, timeout=timeout)
    h = {"Host": f"127.0.0.1:{APP_PORT}"}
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


def main():
    store.ensure_layout()
    server = proxy.Server(("127.0.0.1", APP_PORT), proxy.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.3)

    try:
        # ── seeding on first run ────────────────────────────────────────
        st, body = req("GET", "/api/modes")
        modes = json.loads(body)["modes"]
        ids = [m["id"] for m in modes]
        check("fresh install gets three modes", ids == ["casual", "search", "start"], str(ids))
        start = next(m for m in modes if m["id"] == "start")
        check("guide mode is named", start["name"] == "Getting Started", start["name"])
        check("guide has no prompt or skills",
              start["systemPrompt"] == "" and start["skills"] == [], str(start))
        check("guide order is last", start["order"] == 2, str(start["order"]))

        st, body = req("GET", "/api/chats")
        entries = json.loads(body)["chats"]
        start_chat = next((e for e in entries if e["id"] == "start-chat"), None)
        check("guide chat indexed", start_chat is not None, str(entries))
        check("guide chat owned by guide mode",
              start_chat and start_chat["modeId"] == "start", str(start_chat))

        st, body = req("GET", "/api/chats/start-chat")
        chat = json.loads(body)
        check("guide chat exists", st == 200 and len(chat["messages"]) >= 12, str(st))
        check("every guide message is local",
              all(m.get("local") is True for m in chat["messages"]),
              str([m.get("local") for m in chat["messages"]][:5]))
        joined = " ".join(m["content"] for m in chat["messages"]).lower()
        for topic in ("modes", "search", "skill", "token", "export", "network", "keys"):
            check(f"guide covers {topic}", topic in joined)

        s = store.load_settings()
        check("seeding recorded in settings", s["ui"].get("gettingStartedSeeded") is True,
              str(s["ui"]))
        check("tour not yet flagged as shown", s["ui"].get("guideShown") is False,
              str(s["ui"].get("guideShown")))
        st, body = req("PUT", "/api/settings", {"ui": {"guideShown": True}},
                       headers={"X-Lilchat": "1"})
        check("guide flag saved", json.loads(body)["ui"]["guideShown"] is True, body[:120])
        req("PUT", "/api/settings", {"ui": {"guideShown": False}},
            headers={"X-Lilchat": "1"})

        # ── a second load does not duplicate it ─────────────────────────
        modes2 = store.load_modes()
        check("no duplicate guide mode",
              [m["id"] for m in modes2].count("start") == 1, str([m["id"] for m in modes2]))

        # ── skills round-trip ───────────────────────────────────────────
        casual = next(m for m in modes2 if m["id"] == "casual")
        casual["skills"] = [
            {"name": "SKILL.md", "content": "Be precise.\n\n" * 50},
            {"name": "notes.txt", "content": "Short note."},
        ]
        casual["wordLimit"] = True
        st, body = req("PUT", "/api/modes", {"modes": modes2}, headers={"X-Lilchat": "1"})
        saved = json.loads(body)["modes"]
        casual_saved = next(m for m in saved if m["id"] == "casual")
        check("skills saved", [k["name"] for k in casual_saved["skills"]] == ["SKILL.md", "notes.txt"],
              str([k["name"] for k in casual_saved["skills"]]))
        check("skill content kept", casual_saved["skills"][1]["content"] == "Short note.")
        check("skill content matches input",
              casual_saved["skills"][0]["content"] == "Be precise.\n\n" * 50)
        check("word limit flag stored", casual_saved["wordLimit"] is True,
              str(casual_saved.get("wordLimit")))

        # skills survive a restart of the server (they live in modes.json)
        check("skills on disk", "SKILL.md" in open(store.modes_path()).read())

        # oversized skill is capped, not rejected
        allmodes = store.load_modes()
        for m in allmodes:
            if m["id"] == "casual":
                m["skills"] = [{"name": "huge.md", "content": "x" * 250000}]
        st, body = req("PUT", "/api/modes", {"modes": allmodes}, headers={"X-Lilchat": "1"})
        capped = next(m for m in json.loads(body)["modes"]
                      if m["id"] == "casual")["skills"][0]["content"]
        check("oversized skill is capped", len(capped) == store.MAX_PROMPT, str(len(capped)))

        # ── deleting the guide, then restoring it ──────────────────────
        st, body = req("DELETE", "/api/modes/start", {}, headers={"X-Lilchat": "1"})
        check("guide can be deleted", st == 200, str(st))
        st, body = req("GET", "/api/modes")
        check("guide is gone", "start" not in [m["id"] for m in json.loads(body)["modes"]])
        check("deleting the guide removed its chat",
              store.get_chat("start-chat") is None)
        # loading again must not silently re-add it
        check("seeding does not resurrect it", "start" not in [m["id"] for m in store.load_modes()])

        st, body = req("POST", "/api/getting-started", {}, headers={"X-Lilchat": "1"})
        out = json.loads(body)
        check("restore returns ids", st == 200 and out["modeId"] == "start"
              and out["chatId"] == "start-chat", body[:160])
        st, body = req("GET", "/api/modes")
        restored = [m for m in json.loads(body)["modes"] if m["id"] == "start"]
        check("guide restored", len(restored) == 1, str(len(restored)))
        st, body = req("GET", "/api/chats/start-chat")
        check("guide chat restored with all local messages",
              st == 200 and all(m.get("local") for m in json.loads(body)["messages"]))

        # restoring twice is idempotent
        st, body = req("POST", "/api/getting-started", {}, headers={"X-Lilchat": "1"})
        st, body = req("GET", "/api/modes")
        check("restore is idempotent",
              [m["id"] for m in json.loads(body)["modes"]].count("start") == 1)

        # ── restore needs the write header like every other write ───────
        st, body = req("POST", "/api/getting-started", {})
        check("restore without header refused", st == 403, str(st))

    finally:
        server.shutdown()

    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
