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
    check("export format and version", exp.get("format") == "lilchat" and exp.get("version") == 2,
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
finally:
    server.shutdown()

sys.exit(summary())
