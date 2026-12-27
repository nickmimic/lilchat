# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smoke test for the BUILT app (dist/lilchat.app), not the dev server.

Runs after PyInstaller and signing, from build_app.sh. It launches the real
bundle with a throwaway data dir and a stub model, then checks three things
that only the packaged build can break:

  * the app starts, binds its port and serves the page
  * the page actually ran inside the app's WKWebView (it writes timing marks to
    the app log — nothing else produces those lines)
  * one full streamed reply comes back through the bundle's own relay

Exit code 0 = pass. Not named test_*.py on purpose: run_tests.sh runs before
the build, when the bundle is stale.
"""
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
APP = os.path.join(PROJECT, "dist", "lilchat.app")
BIN = os.path.join(APP, "Contents", "MacOS", "lilchat")

PORT = 8889            # the app's fixed port
STUB_PORT = 9997

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name
          + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        FAILS.append(name)


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for word in ("Smoke ", "test ", "reply."):
                evt = {"choices": [{"delta": {"content": word}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":3}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


def wait_for(url, seconds=45):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.3)
    return False


def _docx_pic_bytes():
    """A .docx holding one real PNG picture (for the vision path)."""
    import io
    import zipfile
    import pymupdf
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    doc_xml = (f'<?xml version="1.0"?><w:document xmlns:w="{W}"><w:body>'
               '<w:p><w:r><w:t>Chart:</w:t></w:r></w:p><w:p><w:r><w:drawing/></w:r></w:p>'
               '</w:body></w:document>')
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/image" Target="media/image1.png"/></Relationships>')
    px = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 40), False)
    px.clear_with(90)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", doc_xml)
        z.writestr("word/_rels/document.xml.rels", rels)
        z.writestr("word/media/image1.png", px.tobytes("png"))
    return buf.getvalue()


def _pdf_bytes():
    """A one-page PDF with a heading, a sentence and a bordered table."""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "Quarterly report", fontsize=16)
    page.insert_text((72, 120), "Revenue grew in the second quarter.", fontsize=11)
    rows = [["Item", "Q1"], ["Revenue", "120"]]
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            rect = pymupdf.Rect(72 + c * 120, 160 + r * 26, 72 + (c + 1) * 120, 160 + (r + 1) * 26)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 4, rect.y0 + 17), cell, fontsize=11)
    raw = doc.tobytes()
    doc.close()
    return raw


def _scan_bytes():
    """A one-page image-only PDF: the same page rendered at 150 dpi as a picture."""
    import pymupdf
    src = pymupdf.open(stream=_pdf_bytes(), filetype="pdf")
    png = src[0].get_pixmap(dpi=150).tobytes("png")
    src.close()
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=png)
    raw = doc.tobytes()
    doc.close()
    return raw


def _extract(payload, timeout=60):
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/extract", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Lilchat": "1"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def main() -> int:
    if not os.path.isfile(BIN):
        print(f"No built app at {APP}. Run ./build_app.sh first.")
        return 1

    # A stray lilchat (or anything else) on the port makes this test lie.
    import socket
    probe = socket.socket()
    try:
        probe.connect(("127.0.0.1", PORT))
        print(f"Port {PORT} is already in use — quit the running lilchat and retry.")
        return 1
    except OSError:
        pass
    finally:
        probe.close()

    root = tempfile.mkdtemp(prefix="lilchat-smoke-")
    data = os.path.join(root, "data")
    logs = os.path.join(root, "logs")
    os.makedirs(data)
    os.makedirs(logs)

    env = dict(os.environ)
    env.update({
        "LILCHAT_DATA_DIR": data,
        "LILCHAT_LOG_DIR": logs,
        "LILCHAT_TEST": "",            # the app is allowed its own data dir
        "PATH": env.get("PATH", ""),
    })

    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
    stub.daemon_threads = True
    threading.Thread(target=stub.serve_forever, daemon=True).start()

    log_path = os.path.join(logs, "lilchat.log")
    proc = subprocess.Popen([BIN], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        # The app writes its own settings on first run; point it at the stub by
        # writing the file before launch instead of clicking Settings.
        settings_path = os.path.join(data, "settings.json")
        for _ in range(50):
            if os.path.exists(settings_path):
                break
            time.sleep(0.2)

        alive = wait_for(f"http://127.0.0.1:{PORT}/api/status", 45)
        check("built app starts and serves the API", alive, "no answer on 8889")
        if not alive:
            return 1

        # Point the app at the stub through its own API (the fresh install
        # defaults to localhost:8086, which may be a real model).
        put = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/api/settings",
            data=json.dumps({"llmBaseUrl": f"http://127.0.0.1:{STUB_PORT}"}).encode(),
            headers={"Content-Type": "application/json", "X-Lilchat": "1"}, method="PUT")
        with urllib.request.urlopen(put, timeout=5) as r:
            saved = json.loads(r.read().decode())
        check("the app accepts its model URL", saved.get("llmBaseUrl", "").endswith(str(STUB_PORT)),
              str(saved.get("llmBaseUrl")))

        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/chat.html", timeout=5) as r:
            page = r.read().decode("utf-8", "replace")
        check("built app serves the page", "id=\"boot\"" in page and "send-btn" in page,
              str(len(page)))
        check("the page in the bundle is the current one",
              "bootDone" in page and "stopGeneration" in page)

        # Proof that the page ran inside the app's WebView: only the page writes
        # these marks, and it cannot run outside a browser engine.
        rendered = False
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                with open(log_path, encoding="utf-8", errors="ignore") as f:
                    body = f.read()
            except OSError:
                body = ""
            if "timing init" in body and "init-rendered" in body:
                rendered = True
                break
            time.sleep(0.4)
        check("the page rendered inside the app's WebView", rendered, log_path)

        # One full reply through the bundle's relay.
        payload = json.dumps({"model": "stub", "stream": True,
                              "messages": [{"role": "user", "content": "hi"}]}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/v1/chat/completions", data=payload,
            headers={"Content-Type": "application/json", "X-Lilchat": "1"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read().decode("utf-8", "replace")
        check("a full reply streams through the built relay",
              "Smoke " in body and "reply." in body and "[DONE]" in body, body[:160])
        check("the usage chunk survives", "completion_tokens" in body, body[-120:])

        # The frozen bundle can read a PDF: PyMuPDF and its MuPDF library made
        # it into the app, tables come out as Markdown, pages render.
        b64 = base64.b64encode(_pdf_bytes()).decode("ascii")
        out = _extract({"name": "report.pdf", "b64": b64})
        item = (out.get("files") or [{}])[0]
        check("the bundle reads a PDF's text and table",
              item.get("kind") == "pdf" and "Quarterly report" in item.get("text", "")
              and "|Revenue|120|" in item.get("text", "")
              and (item.get("meta") or {}).get("tables") == 1, json.dumps(out)[:240])
        pages = _extract({"op": "pages", "name": "report.pdf", "b64": b64, "pages": [1]})
        pimg = (pages.get("images") or [{}])[0]
        check("the bundle renders a PDF page as a picture",
              str(pimg.get("image", "")).startswith("data:image/jpeg;base64,")
              and pimg.get("width", 0) > 0, json.dumps(pages)[:160])
        db64 = base64.b64encode(_docx_pic_bytes()).decode("ascii")
        dpics = _extract({"op": "pictures", "name": "brief.docx", "b64": db64})
        dimg = (dpics.get("images") or [{}])[0]
        check("the bundle reads a Word file's picture for a vision model",
              dimg.get("name") == "brief — picture 1"
              and str(dimg.get("image", "")).startswith("data:image/")
              and dimg.get("width") == 64, json.dumps(dpics)[:160])

        # A scan: recognised as one, then read by Vision through the bundle's
        # own PyObjC bridge.
        sb64 = base64.b64encode(_scan_bytes()).decode("ascii")
        probe = _extract({"name": "scan.pdf", "b64": sb64})
        check("the bundle sees that a scan has no text layer",
              not probe.get("files") and len(probe.get("pendingOcr") or []) == 1,
              json.dumps(probe)[:200])
        ocr = _extract({"name": "scan.pdf", "b64": sb64, "ocr": True}, timeout=90)
        oitem = (ocr.get("files") or [{}])[0]
        check("the bundle reads a scan with Vision",
              (oitem.get("meta") or {}).get("ocr") is True
              and "Quarterly report" in " ".join(oitem.get("text", "").split()),
              json.dumps(ocr)[:240])
    finally:
        stub.shutdown()
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        # Nothing may be left running.
        time.sleep(1)
        left = subprocess.run(["pgrep", "-f", "searx/webapp.py"],
                              capture_output=True, text=True).stdout.strip()
        check("no SearXNG process left behind", left == "", left)
        shutil.rmtree(root, ignore_errors=True)

    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
