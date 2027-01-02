# SPDX-License-Identifier: AGPL-3.0-or-later
"""The document-text setting, the context-window field, context detection and
migrating a long chat into a fresh 'RE:' chat.

Everything runs against the real server with a throwaway data dir; the model
servers for context detection are tiny local sockets.
"""
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, delete, fresh_data, post, put, req, start_server, summary  # noqa: E402

PORT = 8909
DATA = fresh_data("lilchat-context")

import pymupdf  # noqa: E402
import attachments  # noqa: E402
import proxy  # noqa: E402
import store  # noqa: E402

ROOT = tempfile.mkdtemp(prefix="lilchat-ctx-docs-")
server = start_server(PORT)


def get(path):
    st, body, _ = req(PORT, "GET", path)
    try:
        return st, json.loads(body)
    except ValueError:
        return st, body


def b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def jput(path, body):
    st, text, _ = put(PORT, path, body)
    try:
        return st, json.loads(text)
    except ValueError:
        return st, text


def jpost(path, body=None):
    st, text, _ = post(PORT, path, body)
    try:
        return st, json.loads(text)
    except ValueError:
        return st, text


def make_pdf(path, pages=60):
    """A text PDF long enough to pass 30,000 characters around page 11."""
    doc = pymupdf.open()
    para = "Revenue grew in the second quarter while costs stayed flat. " * 30
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(pymupdf.Rect(50, 50, 545, 790), f"Page {i + 1}\n" + para, fontsize=9)
    doc.save(path)
    doc.close()
    return path


def set_setting(key, value):
    st, cur = get("/api/settings")
    cur = {k: cur[k] for k in ("llmBaseUrl", "searxngUrl", "autoStartSearxng", "lanAccess",
                               "searchRegion", "searchProvider")}
    cur[key] = value
    st, body = jput("/api/settings", cur)
    return st, body


def install_mode(mid, **fields):
    st, cur = get("/api/modes")
    base = next(m for m in cur["modes"] if m["id"] == "casual")
    rest = [m for m in cur["modes"] if m["id"] != mid]
    new = dict(base, id=mid, name=fields.pop("name", mid), order=len(rest))
    new.update(fields)
    st, body, _ = put(PORT, "/api/modes", {"modes": rest + [new]})
    return st


def put_chat(cid, mode_id="casual", title=None, messages=None, folder=None):
    chat = {"id": cid, "modeId": mode_id, "title": title or cid,
            "messages": messages or [{"role": "user", "content": "hello"},
                                     {"role": "assistant", "content": "hi"}]}
    if folder:
        chat["folderId"] = folder
    return jput(f"/api/chats/{cid}", chat)


# ── stub model servers for context detection ──────────────────────────────
class VllmStub(BaseHTTPRequestHandler):
    """vLLM: max_model_len inside the /v1/models row."""
    def do_GET(self):
        if self.path.startswith("/v1/models"):
            body = {"object": "list", "data": [{"id": "qwen4", "object": "model", "max_model_len": 32768}]}
        else:
            body = {"detail": "Not Found"}
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


class LmStudioStub(BaseHTTPRequestHandler):
    """LM Studio: plain /v1/models; /api/v0/models carries max_context_length."""
    def do_GET(self):
        if self.path.startswith("/api/v0/models"):
            body = {"data": [{"id": "qwen4", "type": "llm", "max_context_length": 65536}]}
        elif self.path.startswith("/v1/models"):
            body = {"data": [{"id": "qwen4", "object": "model"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


class LlamaCppStub(BaseHTTPRequestHandler):
    """llama.cpp: plain /v1/models; /props has default_generation_settings.n_ctx."""
    def do_GET(self):
        if self.path.startswith("/props"):
            body = {"default_generation_settings": {"n_ctx": 16384}, "model_path": "qwen4.gguf"}
        elif self.path.startswith("/v1/models"):
            body = {"data": [{"id": "qwen4", "object": "model"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


class MlxStub(BaseHTTPRequestHandler):
    """mlx-lm: /v1/models says nothing about context; everything else 404s."""
    def do_GET(self):
        if self.path.startswith("/v1/models"):
            body = {"object": "list", "data": [{"id": "qwen4", "object": "model", "loaded": True}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


def serve_stub(cls, port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


proxies = {}
try:
    # ── A. the document-text setting ───────────────────────────────────────
    st, s = get("/api/settings")
    check("the setting exists with the 30,000 default", st == 200 and s.get("maxDocChars") == 30000,
          str(s.get("maxDocChars")))
    st, s = set_setting("maxDocChars", 100000)
    check("it can be raised", st == 200 and s.get("maxDocChars") == 100000, f"{st} {str(s)[:120]}")
    st, s = get("/api/settings")
    check("and comes back from GET", s.get("maxDocChars") == 100000, str(s.get("maxDocChars")))

    for bad, why in ((4000, "below the 5,000 floor"), (3_000_000, "above the 2,000,000 ceiling"),
                     ("lots", "not a number")):
        st, body = set_setting("maxDocChars", bad)
        check(f"rejected when {why}", st == 400, f"{st} {str(body)[:100]}")
    st, s = get("/api/settings")
    check("a rejected value leaves the setting alone", s.get("maxDocChars") == 100000,
          str(s.get("maxDocChars")))

    # ── B. a long PDF through the HTTP route, at two settings ──────────────
    # The 60-page PDF is just over 100,000 characters (page 60 would cross a
    # 100,000 limit), so 200,000 reads it whole.
    long_pdf = os.path.join(ROOT, "long.pdf")
    make_pdf(long_pdf)
    st, _ = set_setting("maxDocChars", 200000)
    st, whole = jpost("/api/extract", {"name": "long.pdf", "b64": b64(long_pdf)})
    f_whole = (whole.get("files") or [{}])[0]
    check("at 200,000 characters the 60-page PDF is read whole",
          len(whole.get("files") or []) == 1 and f_whole.get("meta", {}).get("truncated") is False
          and len(f_whole.get("text") or "") > 99_000 and "stopped at" not in f_whole.get("text", ""),
          f"{len(f_whole.get('text') or '')} chars {str(f_whole.get('meta'))[:80]}")

    st, _ = set_setting("maxDocChars", 30000)
    st, small = jpost("/api/extract", {"name": "long.pdf", "b64": b64(long_pdf)})
    f_small = (small.get("files") or [{}])[0]
    check("at 30,000 the same PDF is cut at a page boundary with the note",
          len(small.get("files") or []) == 1 and f_small.get("meta", {}).get("truncated") is True
          and len(f_small.get("text") or "") <= 30_200
          and "stopped at the 30,000-character limit" in (f_small.get("text") or ""),
          str(f_small.get("meta")))

    # the in-app picker bridge (attachments.gather) follows the same setting
    st, _ = set_setting("maxDocChars", 200000)
    picked = attachments.gather([long_pdf])
    check("the picker path follows the setting too",
          len(picked["files"]) == 1 and picked["files"][0]["chars"] > 60_000,
          str(picked["files"][0]["chars"] if picked["files"] else picked["skipped"]))

    # a big plain-text file is now read (cut at the limit) instead of refused
    big_txt = os.path.join(ROOT, "big.txt")
    open(big_txt, "w", encoding="utf-8").write("word " * 60_000)   # 300,000 characters
    check("a 300 KB text file is accepted", attachments.skip_reason(big_txt) is None,
          str(attachments.skip_reason(big_txt)))
    st, _ = set_setting("maxDocChars", 30_000)
    clipped = attachments.gather([big_txt])
    cf = (clipped["files"] or [{}])[0]
    check("and cut to the limit with a note, not skipped",
          len(clipped["files"]) == 1 and (cf.get("text") or "").endswith("[stopped at the 30,000-character limit]"),
          str(clipped["skipped"])[:120])
    st, _ = set_setting("maxDocChars", 1_000_000)
    whole = attachments.gather([big_txt])
    check("with a 1,000,000 setting the whole 300,000 characters come through",
          len(whole["files"]) == 1 and len(whole["files"][0]["text"]) == 300_000,
          str(len(whole["files"][0]["text"]) if whole["files"] else whole["skipped"]))

    # ── C. a mode's Context window field ───────────────────────────────────
    st, cur = get("/api/modes")
    check("modes have a contextWindow field (0 = not set)",
          all(m.get("contextWindow") == 0 for m in cur["modes"]),
          str([m.get("contextWindow") for m in cur["modes"]]))
    st = install_mode("ctxmode", name="Ctx mode", contextWindow=131072)
    st2, cur = get("/api/modes")
    m = next(x for x in cur["modes"] if x["id"] == "ctxmode")
    check("a context window saves and reads back", st == 200 and m.get("contextWindow") == 131072,
          f"{st} {m.get('contextWindow')}")
    install_mode("ctxmode", name="Ctx mode", contextWindow=500)
    st2, cur = get("/api/modes")
    m = next(x for x in cur["modes"] if x["id"] == "ctxmode")
    check("a nonsense window (500 tokens) is stored as unset (0)",
          st2 == 200 and m.get("contextWindow") == 0, f"{st2} {m.get('contextWindow')}")

    # ── D. context-window detection from model servers ─────────────────────
    for name, cls, port in (("vllm", VllmStub, 9911), ("lmstudio", LmStudioStub, 9912),
                            ("llamacpp", LlamaCppStub, 9913), ("mlx", MlxStub, 9914)):
        proxies[name] = (serve_stub(cls, port), port)

    def detect(name):
        _, port = proxies[name]
        proxy._models_cache.clear()
        s = store.load_settings()
        s["llmBaseUrl"] = f"http://127.0.0.1:{port}"
        store.save_settings(s)
        return proxy.models_for("lan")

    d = detect("vllm")
    check("vLLM: max_model_len in /v1/models is picked up as the context window",
          (d.get("context") or {}).get("qwen4") == 32768, str(d.get("context")))
    d = detect("lmstudio")
    check("LM Studio: /api/v0/models max_context_length is picked up",
          (d.get("context") or {}).get("qwen4") == 65536, str(d.get("context")))
    d = detect("llamacpp")
    check("llama.cpp: /props n_ctx is picked up for the listed model",
          (d.get("context") or {}).get("qwen4") == 16384, str(d.get("context")))
    d = detect("mlx")
    check("mlx-lm: nothing reported, so nothing invented (empty context map)",
          (d.get("context") or {}) == {}, str(d.get("context")))
    check("and the model list itself still works in every case", d.get("models") == ["qwen4"],
          str(d.get("models")))
    proxy._models_cache.clear()
    st, _ = set_setting("llmBaseUrl", "http://127.0.0.1:8086")

    # ── E. migrating a long chat ───────────────────────────────────────────
    pic = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    st, _ = set_setting("maxDocChars", 200_000)
    msgs = [
        {"role": "user", "content": "read this", "files": [
            {"name": "story.txt", "text": "Once upon a time. " * 500},
            {"name": "dropped.txt", "text": "not sent", "removed": True}]},
        {"role": "assistant", "content": "It is a story."},
        {"role": "user", "content": "what next?", "files": [
            {"name": "scene.png", "image": pic, "width": 1, "height": 1, "tokens": 1}]},
        {"role": "assistant", "content": "A scene."},
    ]
    st, _ = put_chat("long1", title="Story critique", messages=msgs)
    st, rep = jpost("/api/chats/long1/migrate", {"summary": "The user shared a story; we discussed the opening scene."})
    check("migrating returns the new chat and folder",
          st == 200 and rep.get("ok") is True and rep.get("title") == "RE: Story critique"
          and rep.get("folderName") == "Story critique" and rep.get("madeFolder") is True
          and rep.get("files") == 2 and rep.get("chatId") not in (None, "long1"), f"{st} {rep}")

    st, modes_now = get("/api/modes")
    casual = next(x for x in modes_now["modes"] if x["id"] == "casual")
    folder = next((f for f in casual["folders"] if f["id"] == rep.get("folderId")), None)
    check("a folder named after the chat was created in the mode",
          folder is not None and folder["name"] == "Story critique", str(casual["folders"])[:160])
    st, old = get("/api/chats/long1")
    check("the old chat is filed in that folder", old.get("folderId") == rep["folderId"],
          str(old.get("folderId")))
    st, new = get(f"/api/chats/{rep['chatId']}")
    intro = (new.get("messages") or [{}])[0]
    check("the new chat is 'RE: <title>' in the same folder, in the same mode",
          st == 200 and new.get("title") == "RE: Story critique" and new.get("folderId") == rep["folderId"]
          and new.get("modeId") == "casual", f"{st} {new.get('title')} {new.get('folderId')}")
    check("its first message is the summary as a normal user turn",
          len(new.get("messages") or []) == 1 and intro.get("role") == "user"
          and intro.get("summaryOf") == "long1"
          and intro.get("content", "").startswith("Summary of the previous chat “Story critique” (continued here):")
          and "opening scene" in intro.get("content", ""), str(intro.get("content"))[:140])
    files = intro.get("files") or []
    check("the old chat's attachments came along, minus the removed one",
          [f["name"] for f in files] == ["story.txt", "scene.png"], str([f.get("name") for f in files]))
    check("with the text and the picture intact",
          files[0].get("text") == "Once upon a time. " * 500 and files[1].get("image") == pic,
          str({k: (v[:30] if isinstance(v, str) else v) for k, v in files[0].items()}))
    check("the folder lists the old chat then the new one",
          folder is not None and folder.get("order") == ["long1", rep["chatId"]], str(folder.get("order")))
    st, idx = get("/api/chats")
    by_id = {c["id"]: c for c in idx["chats"]}
    check("both chats are in the sidebar index under the folder",
          by_id.get("long1", {}).get("folderId") == rep["folderId"]
          and by_id.get(rep["chatId"], {}).get("folderId") == rep["folderId"],
          str({k: v.get("folderId") for k, v in by_id.items() if k in ("long1", rep.get("chatId"))}))

    # a long file is not cut down by the migration (store ceiling is 2,000,000)
    st, _ = put_chat("longfile", title="Long file", messages=[
        {"role": "user", "content": "x", "files": [{"name": "book.txt", "text": "Z" * 150_000}]},
        {"role": "assistant", "content": "read"}])
    st, rep2 = jpost("/api/chats/longfile/migrate", {"summary": "S"})
    st, nf = get(f"/api/chats/{rep2['chatId']}")
    check("a 150,000-character attachment survives the migration whole",
          len(((nf.get("messages") or [{}])[0].get("files") or [{}])[0].get("text") or "") == 150_000,
          str(len(((nf.get("messages") or [{}])[0].get("files") or [{}])[0].get("text") or "")))

    # same title again → "Story critique 2"
    st, _ = put_chat("long2", title="Story critique")
    st, rep3 = jpost("/api/chats/long2/migrate", {"summary": "Second thread"})
    check("a second chat of the same name gets its own folder, named 'Story critique 2'",
          st == 200 and rep3.get("folderName") == "Story critique 2"
          and rep3.get("folderId") != rep["folderId"], f"{st} {rep3}")

    # a chat already in a folder: no new folder, the new chat goes in that one
    st, modes_now = get("/api/modes")
    casual = next(x for x in modes_now["modes"] if x["id"] == "casual")
    before = len(casual["folders"])
    st, _ = put_chat("filed1", title="Filed chat", folder=rep["folderId"])
    st, rep4 = jpost("/api/chats/filed1/migrate", {"summary": "From inside the folder"})
    st, modes_now = get("/api/modes")
    casual = next(x for x in modes_now["modes"] if x["id"] == "casual")
    f = next((x for x in casual["folders"] if x["id"] == rep["folderId"]), {})
    check("a chat already in a folder migrates without making a new folder",
          st == 200 and rep4.get("madeFolder") is False and rep4.get("folderId") == rep["folderId"]
          and len(casual["folders"]) == before, f"{st} {rep4}")
    check("its RE: chat joins the same folder after it",
          rep4.get("title") == "RE: Filed chat" and f.get("order", [])[-2:] == ["filed1", rep4.get("chatId")],
          str(f.get("order")))

    # refusals
    st, body = jpost("/api/chats/long1/migrate", {"summary": "  "})
    check("an empty summary is refused", st == 400, f"{st} {body}")
    st, body = jpost("/api/chats/long1/migrate", {})
    check("a missing summary is refused", st == 400, f"{st} {body}")
    st, body = jpost("/api/chats/nosuchchat/migrate", {"summary": "x"})
    check("an unknown chat is refused with a plain reason", st == 400 and "no longer exists" in str(body),
          f"{st} {str(body)[:100]}")
    st, text, _ = req(PORT, "POST", "/api/chats/long1/migrate", body={"summary": "x"})
    check("migrating needs the write header", st == 403, str(st))
    re_count = sum(1 for c in get("/api/chats")[1]["chats"] if c.get("title") == "RE: Story critique")
    check("the refusals created nothing (two RE: Story critique chats, from the two good calls)",
          re_count == 2, str(re_count))

    # deleting the RE: chat afterwards is the normal Trash path
    st, body, _ = delete(PORT, f"/api/chats/{rep['chatId']}")
    check("a migrated chat deletes into the Trash like any other", st == 200, f"{st} {body[:80]}")

finally:
    try:
        server.shutdown()
    except Exception:
        pass
    for srv, _ in proxies.values():
        try:
            srv.shutdown()
        except Exception:
            pass
    shutil.rmtree(ROOT, ignore_errors=True)
    shutil.rmtree(os.path.dirname(DATA), ignore_errors=True)

sys.exit(summary())
