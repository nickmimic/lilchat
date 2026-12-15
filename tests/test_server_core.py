# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 2 — the server API: settings, modes, chats, folders, export, guide.

These are the endpoints the page talks to on every click, so they get tested
against the real server in-process, with a throwaway data dir.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import (check, delete, fresh_data, post, put, req,  # noqa: E402
                     start_server, summary)

PORT = 8892

fresh_data("lilchat-server")
server = start_server(PORT)


def _unwrap(result):
    """(status, text, headers) -> (status, parsed json or text)."""
    st, body, _ = result
    try:
        return st, json.loads(body)
    except ValueError:
        return st, body


def get(path):
    return _unwrap(req(PORT, "GET", path))


try:
    # ── first run ─────────────────────────────────────────────────────────
    st, modes = get("/api/modes")
    ids = [m["id"] for m in modes["modes"]]
    check("three built-in modes", st == 200 and ids == ["casual", "search", "start"], str(ids))
    check("orders are 0,1,2", [m["order"] for m in modes["modes"]] == [0, 1, 2],
          str([m["order"] for m in modes["modes"]]))
    check("search mode searches and reads a page",
          [m["search"] for m in modes["modes"]] == [False, True, False]
          and [m["readTop"] for m in modes["modes"]] == [False, True, False],
          str([(m["search"], m["readTop"]) for m in modes["modes"]]))
    check("every mode has an id, name and icon",
          all(m.get("id") and m.get("name") and m.get("icon") for m in modes["modes"]))

    st, s = get("/api/settings")
    check("settings has the documented keys",
          {"llmBaseUrl", "searxngUrl", "lanAccess", "searchRegion", "searchProvider",
           "ui", "window"} <= set(s), str(sorted(s)))
    check("ui starts empty", s["ui"].get("lastMode") is None, str(s["ui"]))
    check("default region is en-US", s["searchRegion"] == "en-US", s["searchRegion"])

    # ── settings validation ───────────────────────────────────────────────
    st, body, _ = put(PORT, "/api/settings", {"searchRegion": "xx-YY"})
    check("unknown region refused", st == 400, f"{st} {body[:80]}")
    st, body, _ = put(PORT, "/api/settings", {"searchProvider": "askjeeves"})
    check("unknown provider refused", st == 400, f"{st} {body[:80]}")
    st, body, _ = put(PORT, "/api/settings", {"llmBaseUrl": "192.168.1.5:8086"})
    check("url without scheme refused", st == 400, f"{st} {body[:80]}")
    st, body, _ = put(PORT, "/api/settings", {"llmBaseUrl": "http://127.0.0.1:1234/"})
    check("trailing slash trimmed", st == 200 and json.loads(body)["llmBaseUrl"] == "http://127.0.0.1:1234",
          body[:120])
    st, body, _ = put(PORT, "/api/settings", {"lanAccess": False})
    check("turning LAN off asks for a restart",
          st == 200 and json.loads(body)["restartRequired"] is True, body[:120])
    put(PORT, "/api/settings", {"lanAccess": True})
    st, body, _ = put(PORT, "/api/settings", {"ui": {"lastMode": "search", "lastChat": "abc"}})
    check("ui keys persist", st == 200, body[:80])
    st, s = get("/api/settings")
    check("ui round-trips", s["ui"]["lastMode"] == "search" and s["ui"]["lastChat"] == "abc",
          str(s["ui"]))

    # ── modes: create, reorder, edit ──────────────────────────────────────
    st, cur = get("/api/modes")
    list_ = cur["modes"]
    new_mode = {"id": "mtest", "name": "Test", "icon": "🧪", "order": 3,
                "provider": "lan", "model": "stub", "search": False,
                "thinking": False, "maxTokens": 512, "systemPrompt": "",
                "skills": [], "folders": []}
    list_.append(new_mode)
    st, body = _unwrap(put(PORT, "/api/modes", {"modes": list_}))
    check("mode created", st == 200, str(body)[:120])
    st, cur = get("/api/modes")
    check("four modes now", len(cur["modes"]) == 4, str([m["id"] for m in cur["modes"]]))
    check("readTop defaults off for a new mode",
          cur["modes"][-1]["readTop"] is False, str(cur["modes"][-1].get("readTop")))

    # a mode cannot smuggle an oversized prompt
    fat = dict(cur["modes"][-1], systemPrompt="x" * 250_000)
    lst = [fat if m["id"] == "mtest" else m for m in cur["modes"]]
    st, body = _unwrap(put(PORT, "/api/modes", {"modes": lst}))
    check("prompt is capped, not rejected", st == 200, str(body)[:120])
    st, cur = get("/api/modes")
    check("prompt capped at 200k",
          len(next(m for m in cur["modes"] if m["id"] == "mtest")["systemPrompt"]) == 200_000)

    # folders: cap and delete
    st, cur = get("/api/modes")
    folders = [{"id": f"f{i}", "name": f"F{i}", "open": True} for i in range(31)]
    lst = [dict(m, folders=folders) if m["id"] == "mtest" else m for m in cur["modes"]]
    st, body = _unwrap(put(PORT, "/api/modes", {"modes": lst}))
    st, cur = get("/api/modes")
    check("folders are capped at 30, not rejected",
          st == 200 and len(next(m for m in cur["modes"] if m["id"] == "mtest")["folders"]) == 30,
          str(len(next(m for m in cur["modes"] if m["id"] == "mtest")["folders"])))

    # ── chats ─────────────────────────────────────────────────────────────
    chat = {"id": "ctest1", "modeId": "mtest", "title": "Hello",
            "messages": [{"role": "user", "content": "hi"},
                         {"role": "assistant", "content": "hello"}]}
    st, body = _unwrap(put(PORT, "/api/chats/ctest1", chat))
    check("chat written", st == 200, str(body)[:120])
    st, back = get("/api/chats/ctest1")
    check("chat read back", st == 200 and len(back["messages"]) == 2, str(back)[:120])
    st, body, _ = put(PORT, "/api/chats/ctest1", {"title": "no messages"})
    check("chat without messages refused", st == 400, f"{st} {body[:80]}")
    st, body, _ = req(PORT, "GET", "/api/chats/../settings")
    check("traversal in a chat id refused", st in (400, 404), f"{st} {body[:80]}")
    st, idx = get("/api/chats")
    check("index lists the chat", any(c["id"] == "ctest1" for c in idx["chats"]), str(idx)[:200])

    # ── folders on a real mode ────────────────────────────────────────────
    st, cur = get("/api/modes")
    lst = [dict(m, folders=[{"id": "fkeep", "name": "Keep", "open": True}])
           if m["id"] == "mtest" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": lst})
    chat["folderId"] = "fkeep"
    put(PORT, "/api/chats/ctest1", chat)
    st, body, _ = delete(PORT, "/api/folders/mtest/fkeep")
    check("folder deleted", st == 200, f"{st} {body[:80]}")
    st, back = get("/api/chats/ctest1")
    check("chat survives folder deletion", st == 200 and not back.get("folderId"), str(back)[:120])

    # ── deleting modes ────────────────────────────────────────────────────
    st, body, _ = delete(PORT, "/api/modes/mtest", {})
    check("mode with chats deleted (chats go with it)", st == 200, f"{st} {body[:80]}")
    st, back, _ = req(PORT, "GET", "/api/chats/ctest1")
    check("its chat is gone", st == 404, f"{st} {back[:80]}")
    st, cur = get("/api/modes")
    check("back to three modes", len(cur["modes"]) == 3, str([m["id"] for m in cur["modes"]]))
    st, body, _ = delete(PORT, "/api/modes/start", {"moveTo": "casual"})
    check("second to last mode can go", st == 200, f"{st} {body[:80]}")
    delete(PORT, "/api/modes/search", {"moveTo": "casual"})
    st, body, _ = delete(PORT, "/api/modes/casual", {})
    check("last mode cannot be deleted", st == 400, f"{st} {body[:80]}")

    # ── getting started ───────────────────────────────────────────────────
    st, body = _unwrap(post(PORT, "/api/getting-started"))
    check("restore returns ids", st == 200 and body.get("chatId") == "start-chat", str(body)[:120])
    st, guide = get("/api/chats/start-chat")
    check("guide has 24 local messages",
          len(guide["messages"]) == 24 and all(m.get("local") for m in guide["messages"]),
          str(len(guide.get("messages", []))))
    check("guide carries a version", guide.get("guideVersion") == 2, str(guide.get("guideVersion")))
    first = guide["createdAt"]
    st, body = _unwrap(post(PORT, "/api/getting-started"))
    st, again = get("/api/chats/start-chat")
    check("restore is idempotent", again["createdAt"] == first and len(again["messages"]) == 24,
          str(again["createdAt"]))
    check("restore reports that it refreshed", body.get("refreshed") is True, str(body)[:120])

    # a guide someone typed into is left alone
    guide["messages"].append({"role": "user", "content": "my note"})
    put(PORT, "/api/chats/start-chat", guide)
    st, body = _unwrap(post(PORT, "/api/getting-started"))
    st, kept = get("/api/chats/start-chat")
    check("touched guide is not replaced",
          body.get("refreshed") is False and len(kept["messages"]) == 25, str(body)[:120])

    # ── export ────────────────────────────────────────────────────────────
    st, exp = get("/api/export")
    check("export format and version", exp.get("format") == "lilchat" and exp.get("version") == 3,
          str(exp)[:120])
    check("export carries mode names",
          all("modeName" in c for c in exp["chats"].values()), str(list(exp["chats"])[:3]))

    # ── models endpoint answers even with nothing configured ──────────────
    st, m = get("/api/models?provider=claude")
    check("models without a key is a 200 with an error",
          st == 200 and m["models"] == [] and m["error"], str(m)[:120])
    st, st_ = get("/api/status")
    check("status shape",
          {"llm", "searxng", "searchBackend", "searchOk"} <= set(st_ or {}), str(st_)[:150])

    # ── result selection: same-domain officials get a numeric third ───────
    import proxy as proxy_mod
    same = [
        {"title": "CPI Home", "url": "https://www.bls.gov/cpi/", "content": "overview", "auth": True},
        {"title": "CPI TOC", "url": "https://www.bls.gov/news/cpi.toc.htm", "content": "contents", "auth": True},
        {"title": "Blog", "url": "https://blog.example/post", "content": "no numbers here", "auth": False},
        {"title": "Wire", "url": "https://wire.example/cpi", "content": "CPI rose 2.9% in November", "auth": False},
    ]
    picked = proxy_mod.choose_results(same)
    check("three results when padding is available", len(picked) == 3,
          str([r["url"] for r in picked]))
    check("third result is the one with a figure",
          picked[2]["url"].startswith("https://wire.example/"), str([r["url"] for r in picked]))
    only_plain = [r for r in same if r["url"] != "https://wire.example/cpi"]
    check("a result without digits is not used for padding",
          len(proxy_mod.choose_results(only_plain)) == 2,
          str([r["url"] for r in proxy_mod.choose_results(only_plain)]))

    # ── modes carry the new fields and migrate old icon glyphs ────────────
    st, cur = get("/api/modes")
    by_id = {m["id"]: m for m in cur["modes"]}
    check("built-in modes use the icon set",
          by_id.get("casual", {}).get("icon") == "svg:chat"
          and by_id.get("search", {}).get("icon") in (None, "svg:search"),
          str({k: by_id.get(k, {}).get("icon") for k in ("casual", "search")}))
    check("every mode has a context warning threshold",
          all(isinstance(m.get("contextWarn"), int) and m["contextWarn"] >= 500
              for m in cur["modes"]), str([m.get("contextWarn") for m in cur["modes"]]))

    # an emoji the user chose is preserved
    st, cur = get("/api/modes")
    list_ = [dict(m, icon="🚀") if m["id"] == "casual" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": list_})
    st, cur = get("/api/modes")
    check("a custom emoji icon survives the round trip",
          next((m for m in cur["modes"] if m["id"] == "casual"), {}).get("icon") == "🚀",
          str(next((m for m in cur["modes"] if m["id"] == "casual"), {}).get("icon")))

    # ── export carries folder order for import ────────────────────────────
    st, cur = get("/api/modes")
    list_ = [dict(m, folders=[{"id": "f1", "name": "Zeta", "open": True},
                              {"id": "f2", "name": "Alpha", "open": True}])
             if m["id"] == "casual" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": list_})
    st, exp = get("/api/export")
    casual = next((m for m in exp.get("modes", []) if m["name"] == "Casual"), None)
    check("export lists modes and their folders in order",
          casual is not None and [f["name"] for f in casual["folders"]] == ["Zeta", "Alpha"],
          str(casual))

    # ── LILCHAT_SLOW_MS really slows the write endpoints ──────────────────
    import time as _time
    os.environ["LILCHAT_SLOW_MS"] = "400"
    st_, cur = get("/api/modes")
    t0 = _time.time()
    put(PORT, "/api/modes", {"modes": cur["modes"]})
    slow_took = _time.time() - t0
    os.environ.pop("LILCHAT_SLOW_MS", None)
    check("LILCHAT_SLOW_MS delays a mode save", slow_took >= 0.35, f"{slow_took:.2f}s")

    # ── attachment text is stored with the message and capped ────────────
    big = "pear\n" * 10000                       # 50,000 characters
    chat = {
        "id": "attachchat", "modeId": "casual", "title": "attach",
        "createdAt": 1700000000000,
        "messages": [
            {"role": "user", "content": "what does it say?",
             "files": [{"name": "big.md", "text": big, "chars": len(big), "tokens": 12500}]},
            {"role": "assistant", "content": "It says pear."},
            {"role": "user", "content": "and again?",
             "files": [{"name": "gone.md", "text": "pear", "removed": True},
                       {"name": "bad.md", "text": 5}]},
        ],
    }
    st, body, _ = put(PORT, "/api/chats/attachchat", chat)
    check("a chat with attachments saves", st == 200, str(st))
    st, kept = get("/api/chats/attachchat")
    msgs = kept.get("messages", [])
    f0 = (msgs[0].get("files") or [{}])[0]
    check("the file text is kept in the chat file", f0.get("text", "").startswith("pear\n"), str(f0)[:80])
    check("the text is capped at 30,000 characters", len(f0.get("text") or "") == 30000,
          str(len(f0.get("text") or "")))
    check("its token count matches the kept text", f0.get("tokens") == 7500, str(f0.get("tokens")))
    f1 = (msgs[2].get("files") or [])
    check("a 'removed' flag survives the round trip",
          len(f1) == 1 and f1[0].get("removed") is True, str(f1))
    check("a file without text is dropped", all(x.get("name") != "bad.md" for x in f1), str(f1))
    st, _, _ = delete(PORT, "/api/chats/attachchat")
    check("the attachment chat deletes", st == 200, str(st))

    # ── follow-ups: export carries the flags, modes carry the new options ──
    wrap = {
        "id": "wrapchat", "modeId": "casual", "title": "wrap", "createdAt": 1700000000000,
        "messages": [
            {"role": "user", "content": "numbered?",
             "files": [{"name": "n.md", "text": "1: a\n2: b", "lineNumbers": True,
                        "removed": True}]},
            {"role": "assistant", "content": "yes"},
        ],
    }
    st, body, _ = put(PORT, "/api/chats/wrapchat", wrap)
    check("a chat with line numbers and removed saves", st == 200, str(st))
    st, exp = get("/api/export")
    ef = exp["chats"]["wrapchat"]["messages"][0]["files"][0]
    check("the export JSON carries 'removed'", ef.get("removed") is True, str(ef)[:120])
    check("the export JSON carries 'lineNumbers'", ef.get("lineNumbers") is True, str(ef)[:120])
    check("the export JSON carries the numbered text", ef.get("text") == "1: a\n2: b", str(ef)[:120])
    st, _, _ = delete(PORT, "/api/chats/wrapchat")
    check("the wrap chat deletes", st == 200, str(st))

    # folder chat order round-trips, and junk ids are dropped
    for cid, title in (("c1", "One"), ("c2", "Two")):
        put(PORT, f"/api/chats/{cid}", {"title": title, "modeId": "casual",
                                        "messages": [{"role": "user", "content": title}]})
    st, cur = get("/api/modes")
    list_ = [dict(m, folders=[{"id": "ford", "name": "Ordered", "open": True,
                               "order": ["c2", "c1", "bad id!", "c2"]}])
             if m["id"] == "casual" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": list_})
    st, cur = get("/api/modes")
    f = next(m for m in cur["modes"] if m["id"] == "casual")["folders"][0]
    check("folder chat order is stored", f.get("order") == ["c2", "c1"],
          str(f.get("order")))
    st, exp = get("/api/export")
    casual = next(m for m in exp["modes"] if m["name"] == "Casual")
    check("the export lists the folder's chat order",
          casual["folders"][0].get("order") == ["c2", "c1"], str(casual["folders"]))
    check("export lists folder names in order",
          [x["name"] for x in casual["folders"]] == ["Ordered"], str(casual["folders"]))

    # a folder with no order (old data) still loads
    list_ = [dict(m, folders=[{"id": "fold", "name": "Legacy", "open": True}])
             if m["id"] == "casual" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": list_})
    st, cur = get("/api/modes")
    f = next(m for m in cur["modes"] if m["id"] == "casual")["folders"][0]
    check("an old folder without an order gets an empty list", f.get("order") == [], str(f))

    # tellDate: default off, round-trips
    st, cur = get("/api/modes")
    casual0 = next(m for m in cur["modes"] if m["id"] == "casual")
    check("tellDate defaults to off", casual0.get("tellDate") is False, str(casual0.get("tellDate")))
    list_ = [dict(m, tellDate=True) if m["id"] == "casual" else m for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": list_})
    st, cur = get("/api/modes")
    check("tellDate round-trips",
          next(m for m in cur["modes"] if m["id"] == "casual").get("tellDate") is True)
    check("other modes keep tellDate off",
          all(m.get("tellDate") is False for m in cur["modes"] if m["id"] != "casual"),
          str([(m["id"], m.get("tellDate")) for m in cur["modes"]]))
finally:
    server.shutdown()

sys.exit(summary())
