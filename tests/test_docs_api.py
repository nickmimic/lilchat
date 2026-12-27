# SPDX-License-Identifier: AGPL-3.0-or-later
"""The document endpoint a LAN browser uses, and the scan-progress stream.

The native app reads picked paths through its own bridge; a plain browser has
no bridge, so it posts the chosen bytes to /api/extract. These checks drive
that route over HTTP with documents made on the spot.
"""
import base64
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, post, req, start_server, summary  # noqa: E402

PORT = 8903
fresh_data("lilchat-docs-api")

import pymupdf  # noqa: E402
import store  # noqa: E402
import attachments  # noqa: E402

ROOT = tempfile.mkdtemp(prefix="lilchat-docs-api-")


def b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def make_pdf(path, pages=1, table=False):
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 80), f"Quarterly report {i + 1}", fontsize=16)
        page.insert_text((72, 120), "Revenue grew in the second quarter.", fontsize=11)
        if table:
            rows = [["Item", "Q1"], ["Revenue", "120"]]
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    rect = pymupdf.Rect(72 + c * 120, 160 + r * 24, 72 + (c + 1) * 120, 160 + (r + 1) * 24)
                    page.draw_rect(rect, color=(0, 0, 0), width=0.8)
                    page.insert_text((rect.x0 + 4, rect.y0 + 16), cell, fontsize=10)
    doc.save(path)
    doc.close()
    return path


def make_scan(path, pages=2):
    src = make_pdf(os.path.join(ROOT, "src.pdf"))
    sdoc = pymupdf.open(src)
    png = sdoc[0].get_pixmap(dpi=150).tobytes("png")
    sdoc.close()
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=png)
    doc.save(path)
    doc.close()
    return path


def make_docx(path):
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    doc_xml = f'''<?xml version="1.0"?><w:document xmlns:w="{W}"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Quarterly report</w:t></w:r></w:p>
<w:p><w:r><w:t>Revenue grew in the second quarter.</w:t></w:r></w:p>
</w:body></w:document>'''
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", doc_xml)
    return path


def make_docx_pic(path):
    """A Word file holding one real picture."""
    import pymupdf
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    doc_xml = f'''<?xml version="1.0"?><w:document xmlns:w="{W}"><w:body>
<w:p><w:r><w:t>A picture:</w:t></w:r></w:p><w:p><w:r><w:drawing/></w:r></w:p></w:body></w:document>'''
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            'Target="media/image1.png"/></Relationships>')
    px = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 40), False)
    px.clear_with(120)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", doc_xml)
        z.writestr("word/_rels/document.xml.rels", rels)
        z.writestr("word/media/image1.png", px.tobytes("png"))
    return path


try:
    server = start_server(PORT)

    # ── a Word file posted from the browser ───────────────────────────────
    st, body, _ = post(PORT, "/api/extract", {"name": "report.docx", "b64": b64(make_docx(os.path.join(ROOT, "r.docx")))})
    d = json.loads(body)
    print("      docx reply:", json.dumps(d)[:200])
    check("a posted .docx comes back as a text attachment",
          st == 200 and d["files"] and d["files"][0]["kind"] == "docx"
          and "# Quarterly report" in d["files"][0]["text"], body[:200])

    # ── a PDF with a table ───────────────────────────────────────────────
    st, body, _ = post(PORT, "/api/extract", {"name": "paper.pdf", "b64": b64(make_pdf(os.path.join(ROOT, "t.pdf"), table=True))})
    d = json.loads(body)
    check("a posted PDF sends back text with its table as Markdown",
          d["files"] and d["files"][0]["kind"] == "pdf"
          and "|Item|Q1|" in d["files"][0]["text"] and "|Revenue|120|" in d["files"][0]["text"]
          and d["files"][0]["meta"]["tables"] == 1,
          json.dumps(d)[:240])
    check("nothing is pending OCR for a text PDF", d["pendingOcr"] == [])

    # ── a scan: pending first, then read with Vision ──────────────────────
    scan = make_scan(os.path.join(ROOT, "scan.pdf"), pages=2)
    st, body, _ = post(PORT, "/api/extract", {"name": "scan.pdf", "b64": b64(scan)})
    d = json.loads(body)
    print("      scan probe:", json.dumps(d)[:200])
    check("a posted scan comes back as pending OCR, not empty",
          d["files"] == [] and len(d["pendingOcr"]) == 1 and d["pendingOcr"][0]["pages"] == 2,
          body[:200])

    # The progress stream, while the scan runs in another thread.
    events = []
    reader_err = []

    def read_sse():
        try:
            conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=40)
            conn.request("GET", "/api/ocr-progress", headers={"Host": f"127.0.0.1:{PORT}"})
            r = conn.getresponse()
            ctype = r.getheader("Content-Type")
            reader_err.append(ctype)
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))
            conn.close()
        except Exception as e:                      # noqa: BLE001
            reader_err.append(repr(e))

    sse_thread = threading.Thread(target=read_sse, daemon=True)
    sse_thread.start()
    time.sleep(0.2)
    t0 = time.time()
    st, body, _ = post(PORT, "/api/extract", {"name": "scan.pdf", "b64": b64(scan), "ocr": True},
                       headers={"X-Lilchat": "1"})
    took = time.time() - t0
    ocr = json.loads(body)
    print(f"      OCR request took {took:.1f}s, sse events: {events}")
    sse_thread.join(timeout=15)
    check("ocr:true returns the scanned text",
          ocr["files"] and ocr["files"][0]["meta"]["ocr"] is True
          and "Quarterly report" in ocr["files"][0]["text"]
          and "Revenue grew" in ocr["files"][0]["text"], body[:240])
    check("the progress stream is server-sent events", "text/event-stream" in str(reader_err), str(reader_err))
    done_vals = [e["done"] for e in events if e.get("total")]
    totals = {e["total"] for e in events if e.get("total")}
    check("it announces the page count and advances page by page",
          totals == {2} and done_vals == sorted(done_vals) and 2 in done_vals
          and 0 in done_vals, str(events))
    check("it ends with the scan no longer active",
          events and events[-1]["active"] is False, str(events[-1] if events else None))
    check("a 2-page scan takes about a second a page", 0.8 < took < 12, f"{took:.1f}s")

    # ── page pictures ─────────────────────────────────────────────────────
    st, body, _ = post(PORT, "/api/extract", {"op": "pages", "name": "paper.pdf",
                                              "b64": b64(make_pdf(os.path.join(ROOT, "p2.pdf"), pages=2)),
                                              "pages": [1, 2, 99]})
    d = json.loads(body)
    check("op:'pages' returns the chosen pages as pictures",
          len(d.get("images") or []) == 2 and d["images"][0]["fromPage"] == 1
          and d["images"][0]["image"].startswith("data:image/jpeg;base64,")
          and d["images"][1]["name"].endswith("page 2"), json.dumps(d)[:200])

    # ── a Word file's pictures ────────────────────────────────────────────
    st, body, _ = post(PORT, "/api/extract", {"op": "pictures", "name": "brief.docx",
                                              "b64": b64(make_docx_pic(os.path.join(ROOT, "brief.docx")))})
    d = json.loads(body)
    check("op:'pictures' returns the Word file's pictures",
          st == 200 and len(d.get("images") or []) == 1
          and d["images"][0]["name"] == "brief — picture 1"
          and d["images"][0]["image"].startswith("data:image/"), json.dumps(d)[:200])
    st, body, _ = post(PORT, "/api/extract", {"op": "pictures", "name": "plain.docx",
                                              "b64": b64(make_docx(os.path.join(ROOT, "plain.docx")))})
    d = json.loads(body)
    check("a Word file without pictures returns an empty list, not an error",
          st == 200 and d.get("images") == [] and not d.get("error"), body[:120])

    # ── refusals and limits ───────────────────────────────────────────────
    st, body, _ = req(PORT, "POST", "/api/extract", body={"name": "paper.pdf", "b64": "AAAA"})
    check("a post without the X-Lilchat header is refused", st == 403, f"{st} {body[:80]}")

    st, body, _ = post(PORT, "/api/extract", {"name": "notes.txt", "b64": base64.b64encode(b"hi").decode()})
    d = json.loads(body)
    check("an unsupported type is skipped with a reason",
          d["files"] == [] and d["skipped"] and "not a document" in d["skipped"][0]["reason"], body[:160])

    st, body, _ = post(PORT, "/api/extract", {"name": "../secret.pdf", "b64": base64.b64encode(b"not a pdf").decode()})
    d = json.loads(body)
    check("a path in the name is reduced to its file name, and a fake PDF is refused",
          d["skipped"] and d["skipped"][0]["name"] == "secret.pdf"
          and "not a readable PDF" in d["skipped"][0]["reason"], body[:160])

    st, body, _ = post(PORT, "/api/extract", {"name": "huge.pdf", "b64": "A" * 29_000_000})
    check("an oversized post is refused as too large", st == 413, f"{st} {body[:80]}")

    st, body, _ = post(PORT, "/api/extract", {"b64": "AAAA"})
    check("a post without a name is a bad request", st == 400, f"{st} {body[:80]}")

    # ── the native bridge only opens paths the picker returned ────────────
    import app
    api = app.Api()
    out = api.ocr_pdf("/etc/passwd", "passwd")
    check("ocr_pdf refuses a path the dialog never returned",
          out["files"] == [] and "not a file you picked" in out["skipped"][0]["reason"], str(out)[:160])
    out = api.pdf_pages("/etc/passwd", "passwd", [1])
    check("pdf_pages refuses one too", out["images"] == [] and "not a file you picked" in out["error"],
          str(out)[:120])
    out = api.docx_pictures("/etc/passwd", "passwd")
    check("docx_pictures refuses a path the dialog never returned",
          out["images"] == [] and "not a file you picked" in out["error"], str(out)[:120])

    # A picked document must carry its path back to the page: that is what the
    # page hands to pdf_pages / docx_pictures when a vision mode attaches it.
    one_pdf = make_pdf(os.path.join(ROOT, "one.pdf"), pages=1)
    one_docx = os.path.join(ROOT, "brief.docx")
    real_panel = app.mixed_open_panel
    app.mixed_open_panel = lambda: [one_pdf, one_docx]
    try:
        picked = api.pick_any()
    finally:
        app.mixed_open_panel = real_panel
    by_name = {f["name"]: f for f in picked["files"]}
    check("a picked PDF carries the path the page needs for its picture pages",
          by_name.get("one.pdf", {}).get("path") == one_pdf, str(by_name.get("one.pdf", {}).get("path")))
    check("a picked Word file carries its path too",
          by_name.get("brief.docx", {}).get("path") == one_docx, str(by_name.get("brief.docx", {}).get("path")))
    pages = api.pdf_pages(by_name["one.pdf"]["path"], "one.pdf", [1])
    check("the picked path is accepted by pdf_pages",
          len(pages.get("images") or []) == 1, str(pages)[:120])
    dpics = api.docx_pictures(by_name["brief.docx"]["path"], "brief.docx")
    check("and by docx_pictures", len(dpics.get("images") or []) == 1, str(dpics)[:120])
    saved = store.clean_message({"role": "user", "content": "x", "files": picked["files"]})
    check("the path is not written into a chat",
          all("path" not in f for f in (saved.get("files") or [])),
          str([sorted(f) for f in saved.get("files") or []]))

    # ── what the store keeps of a page picture and its PDF ─────────────────
    res = attachments.read_named("report.pdf", data=open(make_pdf(os.path.join(ROOT, "s.pdf"), table=True), "rb").read())
    pages = attachments.read_pdf_pages(path=make_pdf(os.path.join(ROOT, "s2.pdf")), name="report.pdf", pages=[1])
    msg = store.clean_message({"role": "user", "content": "x", "files": [
        *[f for f in res["files"] if not f.get("image")], *pages["images"]]})
    kept = msg.get("files") or []
    check("a chat keeps the PDF text, its meta and the page picture",
          len(kept) == 2 and kept[0]["kind"] == "pdf" and kept[0]["meta"]["tables"] == 1
          and kept[1]["image"].startswith("data:image/jpeg;base64,") and kept[1]["tokens"] > 500,
          json.dumps([{k: (v[:40] if isinstance(v, str) else v) for k, v in f.items()} for f in kept])[:300])

    msg2 = store.clean_message({"role": "user", "content": "x", "files": [
        {"name": "brief — picture 1", "image": "data:image/png;base64,AAAA", "width": 10, "height": 10,
         "tokens": 1, "fromDoc": "brief.docx"}]})
    check("a picture from a document keeps the document's name in the chat file",
          (msg2["files"][0].get("fromDoc") == "brief.docx"), str(msg2["files"]))

    server.shutdown()
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

sys.exit(summary())
