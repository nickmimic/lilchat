# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deletes are reversible: chats, modes and folders go to the Trash.

Drives the real server over HTTP: every delete lands in /api/trash with its
payload kept on disk, restore puts it back where it came from, and only the
Trash routes remove anything for good.
"""
import http.client
import json
import os
import shutil
import stat
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, delete, fresh_data, post, put, req, start_server, summary  # noqa: E402

PORT = 8907
DATA = fresh_data("lilchat-trash")

import store  # noqa: E402

server = start_server(PORT)


def get(path):
    st, body, _ = req(PORT, "GET", path)
    try:
        return st, json.loads(body)
    except ValueError:
        return st, body


def jdel(path, body=None):
    st, text, _ = delete(PORT, path, body)
    try:
        return st, json.loads(text)
    except ValueError:
        return st, text


def jreq(method, path, body=None, headers=True):
    h = {"X-Lilchat": "1"} if headers else None
    st, text, _ = req(PORT, method, path, body=body, headers=h)
    try:
        return st, json.loads(text)
    except ValueError:
        return st, text


def trash_items():
    st, body = get("/api/trash")
    return body.get("items", []) if isinstance(body, dict) else []


def install_mode(mid, name, folders=None, template="casual"):
    st, cur = get("/api/modes")
    base = next(m for m in cur["modes"] if m["id"] == template)
    new = dict(base, id=mid, name=name, order=len(cur["modes"]))
    if folders is not None:
        new["folders"] = folders
    st, body, _ = put(PORT, "/api/modes", {"modes": cur["modes"] + [new]})
    return st


def mode_ids():
    st, cur = get("/api/modes")
    return [m["id"] for m in cur["modes"]]


def put_chat(cid, mode_id="casual", title=None, folder=None, extra=None):
    chat = {"id": cid, "modeId": mode_id, "title": title or cid,
            "messages": [{"role": "user", "content": f"hello from {cid}"},
                         {"role": "assistant", "content": "hi"}]}
    if folder:
        chat["folderId"] = folder
    chat.update(extra or {})
    return put(PORT, f"/api/chats/{cid}", chat)


try:
    # ── A. a chat goes to the Trash and comes back ─────────────────────────
    st, body = get("/api/trash")
    check("a fresh install has an empty Trash", st == 200 and body == {"items": []}, str(body)[:120])

    put_chat("delchat1", title="To be trashed")
    st, body = jdel("/api/chats/delchat1")
    check("deleting a chat says it was moved to the Trash", st == 200 and body.get("trashed") is True,
          f"{st} {body}")
    st, _ = get("/api/chats/delchat1")
    check("a trashed chat is no longer readable as a chat", st == 404, str(st))
    check("and it leaves the chat file behind no more",
          not os.path.exists(os.path.join(DATA, "chats", "delchat1.json")))
    st, idx = get("/api/chats")
    check("and it leaves the sidebar index", all(c["id"] != "delchat1" for c in idx["chats"]),
          str([c["id"] for c in idx["chats"]])[:160])
    st, exp = get("/api/export")
    check("and it is not in an export while it sits in the Trash",
          "delchat1" not in (exp.get("chats") or {}), str(list((exp.get("chats") or {}))[:8]))

    items = trash_items()
    check("the Trash lists the deleted chat", len(items) == 1 and items[0].get("kind") == "chat"
          and items[0].get("tid") == "delchat1" and items[0].get("id") == "delchat1",
          json.dumps(items)[:240])
    it = items[0] if items else {}
    check("with the title, the mode it came from and a timestamp",
          it.get("title") == "To be trashed" and it.get("modeName") == "Casual"
          and it.get("deletedAt", 0) > 1_000_000_000_000 and it.get("messages") == 2,
          json.dumps(it)[:240])
    check("and the size of the saved copy", it.get("size", 0) > 0, str(it.get("size")))

    payload = os.path.join(DATA, "trash", "chats", "delchat1.json")
    saved = json.load(open(payload, encoding="utf-8")) if os.path.exists(payload) else {}
    check("the full chat is kept on disk under trash/chats",
          saved.get("title") == "To be trashed" and len(saved.get("messages") or []) == 2,
          str(sorted(saved))[:160])
    check("the saved copy is private to the user (0600)",
          stat.S_IMODE(os.stat(payload).st_mode) == 0o600, oct(stat.S_IMODE(os.stat(payload).st_mode)))
    check("the Trash folder is private too (0700)",
          stat.S_IMODE(os.stat(os.path.join(DATA, "trash")).st_mode) == 0o700,
          oct(stat.S_IMODE(os.stat(os.path.join(DATA, "trash")).st_mode)))

    # deleting is a guarded write, and so is restoring
    st, _, _ = req(PORT, "DELETE", "/api/trash/delchat1")
    check("deleting for good needs the write header", st == 403, str(st))
    st, _, _ = req(PORT, "POST", "/api/trash/delchat1/restore")
    check("restoring needs the write header too", st == 403, str(st))
    check("neither call touched the Trash", len(trash_items()) == 1, str(len(trash_items())))

    st, rep = jreq("POST", "/api/trash/delchat1/restore")
    check("restoring returns a report", st == 200 and rep.get("kind") == "chat"
          and rep.get("id") == "delchat1" and rep.get("chats") == 1, f"{st} {rep}")
    st, back = get("/api/chats/delchat1")
    check("the restored chat is readable with its messages",
          st == 200 and back.get("title") == "To be trashed" and len(back.get("messages") or []) == 2,
          f"{st} {str(back)[:120]}")
    st, idx = get("/api/chats")
    check("and back in the sidebar index", any(c["id"] == "delchat1" for c in idx["chats"]),
          str([c["id"] for c in idx["chats"]])[:160])
    check("the Trash is empty again", trash_items() == [], str(trash_items()))
    check("and the saved copy is removed", not os.path.exists(payload))
    st, rep = jreq("POST", "/api/trash/delchat1/restore")
    check("restoring what is not in the Trash is refused (409)", st == 409, f"{st} {rep}")
    st, rep = jreq("POST", "/api/trash/nope/restore")
    check("restoring an unknown id is refused too", st == 409, f"{st} {rep}")
    st, rep = jreq("POST", "/api/trash/bad%20id/restore")
    check("a malformed Trash id is a 400", st == 400, f"{st} {rep}")

    # a restored chat keeps its attachments (a picture rides inside the chat)
    pic = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    msg = {"role": "user", "content": "what is this?", "files": [
        {"name": "dot.png", "image": pic, "width": 1, "height": 1, "tokens": 1}]}
    put_chat("picchat", title="With picture", extra={"messages": [msg]})
    delete(PORT, "/api/chats/picchat")
    st, rep = jreq("POST", "/api/trash/picchat/restore")
    st, back = get("/api/chats/picchat")
    files = ((back.get("messages") or [{}])[0]).get("files") or []
    check("a trashed chat keeps its picture through the Trash",
          st == 200 and len(files) == 1 and files[0].get("image") == pic, f"{st} {str(files)[:100]}")

    # ── B. a chat whose mode is gone lands in the first mode ───────────────
    install_mode("m1", "Mode One")
    put_chat("orphan1", mode_id="m1", title="From Mode One")
    delete(PORT, "/api/chats/orphan1")
    st, body = jdel("/api/modes/m1", {"moveTo": "casual"})
    check("a chatless mode deletes", st == 200, f"{st} {body}")
    st, rep = jreq("POST", "/api/trash/orphan1/restore")
    st2, back = get("/api/chats/orphan1")
    check("a chat restored after its mode is gone is filed under the first mode",
          st == 200 and rep.get("modeId") == "casual" and st2 == 200 and back.get("modeId") == "casual",
          f"{st} {rep} {back.get('modeId')}")
    check("and does not hide in the sidebar", any(c["id"] == "orphan1" for c in get("/api/chats")[1]["chats"]))
    st, rep = jreq("DELETE", "/api/trash/m1")
    check("the empty mode left in the Trash purges cleanly", st == 200 and rep.get("removed") == 1,
          f"{st} {rep}")
    check("Trash empty before the next section", trash_items() == [], str(trash_items()))

    # ── C. deleting a mode takes its chats to the Trash, restore brings them back
    st = install_mode("mtest", "Mode Test", folders=[{"id": "f1", "name": "Pieces", "open": True}])
    check("test mode created", st == 200, str(st))
    put_chat("mc1", mode_id="mtest", title="In folder", folder="f1")
    put_chat("mc2", mode_id="mtest", title="Loose")
    st, body = jdel("/api/modes/mtest", {})
    check("mode with chats deletes", st == 200 and body.get("trashed") is True, f"{st} {body}")
    check("the mode is gone from the list", "mtest" not in mode_ids(), str(mode_ids()))
    st, _ = get("/api/chats/mc1")
    st2, _ = get("/api/chats/mc2")
    check("its chats are no longer active chats", st == 404 and st2 == 404, f"{st} {st2}")
    items = trash_items()
    tops = [i for i in items if i.get("tid") == "mtest"]
    kids = [i for i in items if i.get("kind") == "chat" and i.get("parentTid") == "mtest"]
    check("the Trash shows the mode first, with its chat and folder counts",
          len(tops) == 1 and items[0].get("kind") == "mode" and tops[0].get("title") == "Mode Test"
          and tops[0].get("chats") == 2 and tops[0].get("folders") == 1, json.dumps(tops)[:240])
    check("the chats deleted with the mode remember which mode took them",
          sorted(k.get("id") for k in kids) == ["mc1", "mc2"], str([k.get("id") for k in kids]))
    mp = os.path.join(DATA, "trash", "modes", "mtest.json")
    saved_mode = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else {}
    check("the whole mode is kept (prompt, folders, settings)",
          saved_mode.get("id") == "mtest" and isinstance(saved_mode.get("folders"), list)
          and saved_mode.get("folders") and "systemPrompt" in saved_mode,
          str(sorted(saved_mode))[:160])

    st, rep = jreq("POST", "/api/trash/mtest/restore")
    check("restoring the mode reports what came back",
          st == 200 and rep.get("modes") == 1 and rep.get("chats") == 2 and rep.get("folders") == 1,
          f"{st} {rep}")
    check("the mode is back", "mtest" in mode_ids(), str(mode_ids()))
    st, modes_now = get("/api/modes")
    mtest = next((m for m in modes_now["modes"] if m["id"] == "mtest"), {})
    check("with its folder", any(f.get("id") == "f1" and f.get("name") == "Pieces"
                                 for f in mtest.get("folders") or []), str(mtest.get("folders"))[:160])
    st, c1 = get("/api/chats/mc1")
    st2, c2 = get("/api/chats/mc2")
    check("and the chats deleted with it are back in it",
          st == 200 and st2 == 200 and c1.get("modeId") == "mtest" and c2.get("modeId") == "mtest",
          f"{st} {st2} {c1.get('modeId')} {c2.get('modeId')}")
    check("both are in the sidebar again",
          {"mc1", "mc2"} <= {c["id"] for c in get("/api/chats")[1]["chats"]})
    check("the Trash is empty after restoring the mode", trash_items() == [], str(trash_items()))
    check("and the mode's saved copy is gone", not os.path.exists(mp))

    # moved chats are not "deleted with" the mode
    install_mode("m2", "Mode Two")
    put_chat("x1", mode_id="m2", title="Moved one")
    put_chat("x2", mode_id="m2", title="Moved two")
    st, body = jdel("/api/modes/m2", {"moveTo": "casual"})
    check("a mode deleted with moveTo sends its chats to the target", st == 200, f"{st} {body}")
    st, x1 = get("/api/chats/x1")
    check("moved chats stay active in the target mode", st == 200 and x1.get("modeId") == "casual",
          f"{st} {x1.get('modeId')}")
    items = trash_items()
    check("and only the mode itself is in the Trash",
          len(items) == 1 and items[0].get("kind") == "mode" and items[0].get("chats") == 0,
          json.dumps(items)[:200])
    check("the Trash says where its chats went", items[0].get("movedTo") == "Casual", str(items[0].get("movedTo")))
    st, rep = jreq("POST", "/api/trash/m2/restore")
    check("restoring a mode deleted with moveTo brings no chats back",
          st == 200 and rep.get("modes") == 1 and rep.get("chats") == 0, f"{st} {rep}")
    check("the moved chats still belong to the target", get("/api/chats/x1")[1].get("modeId") == "casual")

    # id clash on restore
    install_mode("m3", "Mode Three")
    put_chat("m3chat", mode_id="m3", title="M3 chat")
    delete(PORT, "/api/modes/m3", {})
    install_mode("m3", "Impostor")
    st, rep = jreq("POST", "/api/trash/m3/restore")
    check("restoring a mode whose id is taken again is refused, with a readable reason",
          st == 409 and "already exists" in str(rep.get("error", "")), f"{st} {rep}")
    st, rep = jreq("DELETE", "/api/trash/m3")
    check("that trashed mode still purges, taking its chat along",
          st == 200 and rep.get("removed") == 2, f"{st} {rep}")

    # ── D. folders ─────────────────────────────────────────────────────────
    st, body = jdel("/api/folders/mtest/f1")
    check("a folder deletes", st == 200 and body.get("trashed") is True, f"{st} {body}")
    st, c1 = get("/api/chats/mc1")
    check("its chats go back to the main list, none is deleted",
          st == 200 and not c1.get("folderId"), str(c1.get("folderId")))
    items = trash_items()
    fit = next((i for i in items if i.get("kind") == "folder"), {})
    check("the folder is listed in the Trash with its mode",
          fit.get("title") == "Pieces" and fit.get("modeName") == "Mode Test"
          and fit.get("tid") == "f1", json.dumps(fit)[:200])
    st, rep = jreq("POST", "/api/trash/f1/restore")
    modes_now = get("/api/modes")[1]["modes"]
    mtest = next((m for m in modes_now if m["id"] == "mtest"), {})
    check("restoring the folder puts it back in its mode",
          st == 200 and rep.get("folders") == 1 and any(f.get("id") == "f1" for f in mtest.get("folders") or []),
          f"{st} {rep}")
    check("the folder's chats stay in the main list until dragged back in",
          not get("/api/chats/mc1")[1].get("folderId"))

    # folder whose mode is gone, and a folder id that is taken again
    st, cur = get("/api/modes")
    lst = cur["modes"] + [dict(next(m for m in cur["modes"] if m["id"] == "mtest"),
                               id="mfold", name="Mode Fold", folders=[])]
    put(PORT, "/api/modes", {"modes": lst})
    # give the mode a folder by saving the mode with it
    st, cur = get("/api/modes")
    lst = [dict(m, folders=[{"id": "f9", "name": "Keep me", "open": True}]) if m["id"] == "mfold" else m
           for m in cur["modes"]]
    put(PORT, "/api/modes", {"modes": lst})
    delete(PORT, "/api/folders/mfold/f9")
    delete(PORT, "/api/modes/mfold", {"moveTo": "casual"})
    st, rep = jreq("POST", "/api/trash/f9/restore")
    check("restoring a folder whose mode is in the Trash asks for the mode first",
          st == 409 and "restore that mode first" in str(rep.get("error", "")), f"{st} {rep}")
    st, rep = jreq("POST", "/api/trash/mfold/restore")
    check("the mode restores", st == 200, f"{st} {rep}")
    st, rep = jreq("POST", "/api/trash/f9/restore")
    check("then the folder restores into it", st == 200 and rep.get("folders") == 1, f"{st} {rep}")

    # ── E. permanent deletion ──────────────────────────────────────────────
    put_chat("p1", title="Purge me")
    delete(PORT, "/api/chats/p1")
    st, rep = jreq("DELETE", "/api/trash/p1")
    check("deleting one Trash item for good reports it", st == 200 and rep.get("removed") == 1,
          f"{st} {rep}")
    check("the saved copy is gone from disk",
          not os.path.exists(os.path.join(DATA, "trash", "chats", "p1.json")))
    check("and it is no longer in the Trash", all(i.get("tid") != "p1" for i in trash_items()))
    st, rep = jreq("DELETE", "/api/trash/p1")
    check("purging it twice is a 404", st == 404, f"{st} {rep}")
    st, rep = jreq("DELETE", "/api/trash/bad%20id")
    check("a malformed id on purge is a 400", st == 400, f"{st} {rep}")

    install_mode("pm", "Purge Mode")
    put_chat("pm1", mode_id="pm", title="PM one")
    put_chat("pm2", mode_id="pm", title="PM two")
    delete(PORT, "/api/modes/pm", {})
    st, rep = jreq("DELETE", "/api/trash/pm")
    check("deleting a trashed mode for good also removes the chats that went with it",
          st == 200 and rep.get("removed") == 3, f"{st} {rep}")
    left = os.listdir(os.path.join(DATA, "trash", "chats")) if os.path.isdir(os.path.join(DATA, "trash", "chats")) else []
    check("their saved copies are gone", not ({"pm1.json", "pm2.json"} & set(left)), str(left))
    check("the Trash is empty", trash_items() == [], str(trash_items()))
    check("and the mode's saved copy is gone too",
          not os.path.exists(os.path.join(DATA, "trash", "modes", "pm.json")))

    put_chat("e1", title="Empty one")
    put_chat("e2", title="Empty two")
    delete(PORT, "/api/chats/e1")
    delete(PORT, "/api/chats/e2")
    check("two chats wait in the Trash", len(trash_items()) == 2, str(len(trash_items())))
    st, rep = jreq("DELETE", "/api/trash")
    check("Empty Trash removes both", st == 200 and rep.get("removed") == 2, f"{st} {rep}")
    check("the Trash is empty afterwards", trash_items() == [])
    left = os.listdir(os.path.join(DATA, "trash", "chats")) if os.path.isdir(os.path.join(DATA, "trash", "chats")) else []
    check("no saved chat copies remain", left == [], str(left))
    st, rep = jreq("DELETE", "/api/trash")
    check("emptying an empty Trash is fine (0 removed)", st == 200 and rep.get("removed") == 0, f"{st} {rep}")

    # ── F. the Trash survives a restart ────────────────────────────────────
    put_chat("survivor", title="Across a restart")
    delete(PORT, "/api/chats/survivor")
    server.shutdown()
    server.server_close()
    server = start_server(PORT)
    items = trash_items()
    check("a restart keeps what is in the Trash",
          len(items) == 1 and items[0].get("tid") == "survivor" and items[0].get("title") == "Across a restart",
          json.dumps(items)[:200])
    st, rep = jreq("POST", "/api/trash/survivor/restore")
    st2, back = get("/api/chats/survivor")
    check("and it restores after the restart too", st == 200 and st2 == 200
          and back.get("title") == "Across a restart", f"{st} {st2} {rep}")
    check("Trash emptied at the end of the run", trash_items() == [])

    # ── G. the HTTP surface is small and guarded ───────────────────────────
    st, body, _ = req(PORT, "GET", "/api/trash/survivor")
    check("only GET /api/trash exists for reading", st == 404, f"{st} {body[:80]}")
    st, body = jreq("POST", "/api/trash/survivor/delete")
    check("an unknown Trash action is a 404", st == 404, f"{st} {body}")
    st, body, _ = req(PORT, "DELETE", "/api/trash")
    check("Empty Trash cannot be called without the write header", st == 403, f"{st} {body[:80]}")

finally:
    try:
        server.shutdown()
    except Exception:
        pass
    shutil.rmtree(ROOT := os.path.dirname(DATA), ignore_errors=True)

sys.exit(summary())
