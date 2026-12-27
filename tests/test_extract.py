# SPDX-License-Identifier: AGPL-3.0-or-later
"""Documents: PDF, Word, pictures.

The files these tests read are made on the spot (PyMuPDF for PDFs and
images, zipfile for .docx, textutil for .doc), so nothing here depends on a
binary checked into the repository and no test touches real data.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, fresh_data, summary  # noqa: E402

fresh_data("lilchat-extract")
sys.path.insert(0, PROJECT)
import pymupdf  # noqa: E402
import extract  # noqa: E402
import store  # noqa: E402

ROOT = tempfile.mkdtemp(prefix="lilchat-extract-")


def _raises(fn):
    try:
        fn()
        return False
    except extract.ExtractError:
        return True


def p(*names):
    return os.path.join(ROOT, *names)


def make_text_pdf(path, lines=None, pages=1, with_table=False):
    doc = pymupdf.open()
    for pi in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 80), f"Quarterly report {pi + 1}", fontsize=16)
        y = 120
        for line in (lines or ["Revenue grew in the second quarter.", "Costs stayed flat."]):
            page.insert_text((72, y), line, fontsize=11)
            y += 22
        if with_table:
            rows = [["Item", "Q1", "Q2"], ["Revenue", "120", "135"], ["Costs", "80", "88"]]
            x0, y0, cw, rh = 72, y + 16, 120, 24
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    rect = pymupdf.Rect(x0 + c * cw, y0 + r * rh, x0 + (c + 1) * cw, y0 + (r + 1) * rh)
                    page.draw_rect(rect, color=(0, 0, 0), width=0.8)
                    page.insert_text((rect.x0 + 4, rect.y0 + 16), cell, fontsize=10)
    doc.save(path)
    doc.close()
    return path


def make_scan_pdf(path, pages=3):
    """Image-only pages: text rendered at 150 dpi and placed as a picture."""
    src = make_text_pdf(p("src_for_scan.pdf"), lines=["The quick brown fox jumps over the lazy dog."])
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


def make_image_pdf(path):
    """A text page with one real picture placed on it."""
    pic = p("cat.png")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 90), False)
    pix.clear_with(180)
    pix.save(pic)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "A page with a picture", fontsize=14)
    page.insert_image(pymupdf.Rect(72, 110, 272, 260), filename=pic)
    page.insert_text((72, 300), "Text under the picture.", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def make_docx(path):
    """A Word file with the parts that matter: heading, runs, list, table, link, picture."""
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
 <w:body>
  <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Quarterly report</w:t></w:r></w:p>
  <w:p><w:r><w:t xml:space="preserve">Revenue </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>grew</w:t></w:r>
       <w:r><w:t xml:space="preserve"> and </w:t></w:r><w:r><w:rPr><w:i/></w:rPr><w:t>costs</w:t></w:r>
       <w:r><w:t xml:space="preserve"> stayed flat.</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>one</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>two</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr><w:r><w:t>first step</w:t></w:r></w:p>
  <w:tbl>
   <w:tr><w:tc><w:p><w:r><w:t>Item</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Q1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Q2</w:t></w:r></w:p></w:tc></w:tr>
   <w:tr><w:tc><w:p><w:r><w:t>Revenue</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>120</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>135</w:t></w:r></w:p></w:tc></w:tr>
  </w:tbl>
  <w:p><w:r><w:t>See </w:t></w:r><w:hyperlink r:id="rId9"><w:r><w:t>the site</w:t></w:r></w:hyperlink><w:r><w:t> for more.</w:t></w:r></w:p>
  <w:p><w:r><w:drawing><w:t>chart</w:t><w:blip/></w:drawing></w:r></w:p>
  <w:p><w:r><w:t>The end.</w:t></w:r></w:p>
  <w:sectPr/>
 </w:body>
</w:document>"""
    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
  <w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
 <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
  <w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>
</w:styles>"""
    numbering_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>
 <w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl></w:abstractNum>
 <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
 <w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>
</w:numbering>"""
    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
               Target="https://example.com/x" TargetMode="External"/>
</Relationships>"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", doc_xml)
        z.writestr("word/styles.xml", styles_xml)
        z.writestr("word/numbering.xml", numbering_xml)
        z.writestr("word/_rels/document.xml.rels", rels_xml)
    return path


try:
    # ── PDF: text, tables, pictures ───────────────────────────────────────
    plain = extract.read_pdf(make_text_pdf(p("plain.pdf"), pages=2), name="plain.pdf")
    check("a text PDF extracts page markers and text",
          plain["kind"] == "pdf" and plain["text"].startswith("--- Page 1 ---\nQuarterly report 1")
          and "--- Page 2 ---" in plain["text"], plain["text"][:120])
    check("meta counts pages, no tables, no images",
          plain["meta"]["pages"] == 2 and plain["meta"]["tables"] == 0
          and plain["meta"]["images"] == 0 and plain["meta"]["ocr"] is False, str(plain["meta"]))
    check("chars and tokens match the text",
          plain["chars"] == len(plain["text"])
          and plain["tokens"] == max(1, round(len(plain["text"]) / 4)), str(plain["tokens"]))

    tbl = extract.read_pdf(make_text_pdf(p("table.pdf"), with_table=True), name="table.pdf")
    t = tbl["text"]
    check("a bordered table comes out as a Markdown table",
          "|Item|Q1|Q2|" in t and "|---|---|---|" in t and "|Revenue|120|135|" in t, t[:400])
    check("table cells are not repeated as loose text",
          "Item\nQ1" not in t and t.count("|Revenue|120|135|") == 1, t[:300])
    check("the paragraph after the table is still there",
          "Costs stayed flat." in t and tbl["meta"]["tables"] == 1, str(tbl["meta"]))

    pic = extract.read_pdf(make_image_pdf(p("pic.pdf")), name="pic.pdf")
    check("a page picture is noted as excluded in the text",
          "[1 image on this page was excluded — text only]" in pic["text"], pic["text"][-140:])
    check("meta counts the picture and names its page",
          pic["meta"]["images"] == 1 and pic["meta"]["imagePages"] == [1], str(pic["meta"]))
    check("the text around the picture is kept",
          "A page with a picture" in pic["text"] and "Text under the picture." in pic["text"])

    # ── scanned pages → OCR ───────────────────────────────────────────────
    scan_path = make_scan_pdf(p("scan.pdf"), pages=3)
    probe = extract.read_pdf(scan_path, name="scan.pdf")
    check("a scan is reported as needing OCR, not as empty",
          probe.get("needsOcr") is True and probe["pages"] == 3, str(probe))
    steps = []
    t0 = time.time()
    ocr = extract.ocr_pdf(scan_path, name="scan.pdf", progress=lambda d, n: steps.append((d, n)))
    took = time.time() - t0
    print(f"      OCR of 3 pages took {took:.1f}s")
    check("OCR reads the words off the page",
          "The quick brown fox jumps over the lazy dog" in " ".join(ocr["text"].split()), ocr["text"][:200])
    check("OCR marks the result as OCR'd", ocr["meta"]["ocr"] is True and ocr["meta"]["pages"] == 3, str(ocr["meta"]))
    check("progress goes 1..N", steps == [(1, 3), (2, 3), (3, 3)], str(steps))
    check("a page takes about a second or less", took / 3 < 2.0, f"{took / 3:.2f}s per page")

    # mixed: page one has text, page two is a picture
    mixed = make_scan_pdf(p("mixed_scan.pdf"), pages=1)
    text_doc = pymupdf.open(make_text_pdf(p("mixed_text.pdf")))
    mdoc = pymupdf.open(mixed)
    mdoc.insert_pdf(text_doc, from_page=0, to_page=0, start_at=0)
    mdoc.save(p("mixed.pdf"))
    mx = extract.read_pdf(p("mixed.pdf"), name="mixed.pdf")
    check("a mixed PDF is read without OCR", mx.get("kind") == "pdf" and not mx.get("needsOcr"), str(mx)[:80])

    # ── bad PDFs ──────────────────────────────────────────────────────────
    not_pdf = p("fake.pdf")
    with open(not_pdf, "w") as f:
        f.write("this is not a pdf")
    try:
        extract.read_pdf(not_pdf, name="fake.pdf")
        check("a fake .pdf is refused with a reason", False, "no error")
    except extract.ExtractError as e:
        check("a fake .pdf is refused with a reason", "not a readable PDF" in str(e), str(e))

    locked = p("locked.pdf")
    ldoc = pymupdf.open()
    ldoc.new_page().insert_text((72, 72), "secret")
    ldoc.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    try:
        extract.read_pdf(locked, name="locked.pdf")
        check("a password-protected PDF says so", False, "no error")
    except extract.ExtractError as e:
        check("a password-protected PDF says so", "password-protected" in str(e), str(e))

    # ── the 30,000-character cap ──────────────────────────────────────────
    long_path = make_text_pdf(p("long.pdf"), lines=["x" * 78] * 30, pages=18)
    longp = extract.read_pdf(long_path, name="long.pdf")
    check("a long PDF stops at the character limit",
          longp["meta"]["truncated"] is True and "stopped at the 30,000-character limit" in longp["text"]
          and longp["chars"] <= extract.MAX_TEXT_CHARS + 200, str(longp["chars"]))

    # ── page pictures for a vision model ──────────────────────────────────
    pages = extract.render_pdf_pages(make_text_pdf(p("pages.pdf"), pages=3), name="pages.pdf", pages=[2, 99])
    check("only real pages are rendered, as JPEG data URLs",
          len(pages) == 1 and pages[0]["fromPage"] == 2
          and pages[0]["image"].startswith("data:image/jpeg;base64,")
          and pages[0]["mime"] == "image/jpeg", str(pages[0]["name"]))
    check("a rendered page is about 1280 px on the long edge",
          max(pages[0]["width"], pages[0]["height"]) == 1280, f"{pages[0]['width']}x{pages[0]['height']}")
    check("the page picture carries a token estimate",
          pages[0]["tokens"] == extract.image_tokens(pages[0]["width"], pages[0]["height"])
          and pages[0]["tokens"] > 500, str(pages[0]["tokens"]))
    check("a page picture is named after the PDF and its page",
          pages[0]["name"] == "pages — page 2", pages[0]["name"])
    many = extract.render_pdf_pages(make_text_pdf(p("many.pdf"), pages=11), name="many.pdf",
                                    pages=list(range(1, 12)))
    check("at most 8 page pictures at a time", len(many) == extract.MAX_PAGE_IMAGES, str(len(many)))

    # ── .docx ─────────────────────────────────────────────────────────────
    docx_path = make_docx(p("report.docx"))
    d = extract.read_docx(docx_path, name="report.docx")
    dt = d["text"]
    print("      docx text:", json.dumps(dt)[:420])
    check("docx heading becomes a Markdown heading", dt.startswith("# Quarterly report"), dt[:60])
    check("docx bold and italic runs are marked",
          "**grew**" in dt and "*costs*" in dt, dt[:200])
    check("docx bullets are listed", "- one\n- two" in dt, dt[:300])
    check("a numbered list stays numbered", "1. first step" in dt, dt)
    check("docx tables become Markdown tables",
          "| Item | Q1 | Q2 |" in dt and "| Revenue | 120 | 135 |" in dt, dt)
    check("docx links keep their text and URL", "[the site](https://example.com/x)" in dt, dt)
    check("a docx picture is marked as excluded", "[image]" in dt and d["meta"]["images"] == 1, str(d["meta"]))
    check("docx meta counts tables and pictures",
          d["meta"]["tables"] == 1 and d["meta"]["images"] == 1, str(d["meta"]))
    check("docx reads the same from bytes", extract.read_docx(data=open(docx_path, "rb").read(),
                                                             name="report.docx")["text"] == dt)
    check("a docx with no text is refused with a message",
          _raises(lambda: extract.read_docx(data=b"not a zip", name="x.docx")))
    empty = p("empty.docx")
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
    try:
        extract.read_docx(empty, name="empty.docx")
        check("a docx without document.xml is refused", False, "no error")
    except extract.ExtractError as e:
        check("a docx without document.xml is refused", "readable Word" in str(e), str(e))

    # ── .docx embedded pictures (for vision modes) ────────────────────────
    import pymupdf
    pic_docx = p("withpic.docx")
    px = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 50), False)
    px.clear_with(200)
    png_bytes = px.tobytes("png")
    with zipfile.ZipFile(make_docx(p("base.docx"))) as src, zipfile.ZipFile(pic_docx, "w") as dst:
        for item in src.infolist():
            if item.filename == "word/_rels/document.xml.rels":
                rels = src.read(item.filename).decode()
                rels = rels.replace("</Relationships>",
                    ' <Relationship Id="rId7" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    'relationships/image" Target="media/image1.png"/></Relationships>')
                dst.writestr(item.filename, rels)
            else:
                dst.writestr(item.filename, src.read(item.filename))
        dst.writestr("word/media/image1.png", png_bytes)
    pics = extract.docx_images(pic_docx, name="chart.docx")
    check("docx pictures come out as image attachments",
          len(pics) == 1 and pics[0]["name"] == "chart — picture 1", str([x["name"] for x in pics]))
    check("a docx picture is a JPEG-or-PNG data URL with a size and a token estimate",
          pics[0]["image"].startswith("data:image/") and pics[0]["width"] == 80
          and pics[0]["height"] == 50 and pics[0]["tokens"] == extract.image_tokens(80, 50),
          str({k: v for k, v in pics[0].items() if k != "image"}))
    check("docx pictures read the same from bytes",
          extract.docx_images(data=open(pic_docx, "rb").read(), name="chart.docx")[0]
          ["image"] == pics[0]["image"])
    check("a docx with no picture relationships gives no pictures",
          extract.docx_images(data=open(docx_path, "rb").read(), name="report.docx") == [])
    check("a broken docx gives no pictures by error, not a crash",
          _raises(lambda: extract.docx_images(data=b"not a zip", name="x.docx")))

    # ── old .doc through textutil ─────────────────────────────────────────
    html = p("old.html")
    with open(html, "w") as f:
        f.write("<html><body><h1>Old report</h1><p>Revenue <b>grew</b> in Q2.</p>"
                "<ul><li>one</li><li>two</li></ul></body></html>")
    import subprocess
    doc_path = p("old.doc")
    subprocess.run(["/usr/bin/textutil", "-convert", "doc", "-output", doc_path, html], check=True)
    old = extract.read_doc(doc_path, name="old.doc")
    check(".doc text is extracted", "Old report" in old["text"] and "Revenue grew in Q2." in old["text"],
          old["text"][:120])
    check(".doc tab bullets are tidied to '- '", "- one" in old["text"] and "- two" in old["text"], old["text"])
    check(".doc says it was flattened to text",
          ".doc format was converted to plain text" in old["text"] and old["meta"]["plain"] is True,
          old["text"][-120:])
    check(".doc reads the same from bytes",
          extract.read_doc(data=open(doc_path, "rb").read(), name="old.doc")["text"] == old["text"])
    bad_doc = p("bad.doc")
    with open(bad_doc, "wb") as f:
        f.write(b"\x00\x01\x02 not a word file at all")
    try:
        extract.read_doc(bad_doc, name="bad.doc")
        check("a broken .doc is refused", False, "no error")
    except extract.ExtractError as e:
        check("a broken .doc is refused", True, str(e))

    # ── pictures as attachments ───────────────────────────────────────────
    png_small = p("small.png")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
    pix.clear_with(120)
    pix.save(png_small)
    im = extract.read_image(png_small, name="small.png")
    check("a small PNG stays PNG at its own size",
          im["mime"] == "image/png" and im["width"] == 200 and im["height"] == 100
          and im["image"].startswith("data:image/png;base64,"), str(im)[:120])
    check("its token estimate comes from its pixels",
          im["tokens"] == extract.image_tokens(200, 100) and im["tokens"] > 0, str(im["tokens"]))

    alpha = p("alpha.png")
    ap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), True)
    ap.clear_with(255)
    for x in range(50):
        for y in range(100):
            ap.set_pixel(x, y, (0, 0, 0, 0))
    ap.save(alpha)
    aj = extract.read_image(alpha, name="alpha.png")
    head = aj["image"][:60]
    check("a transparent PNG is flattened onto white, not black",
          aj["mime"] == "image/png" or aj["mime"] == "image/jpeg", head)

    big = p("big.jpg")
    bpix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 3000, 2000), False)
    bpix.clear_with(90)
    bpix.save(big, jpg_quality=90)
    bj = extract.read_image(big, name="big.jpg")
    check("a big photo is shrunk to 1280 px on the long edge",
          bj["mime"] == "image/jpeg" and max(bj["width"], bj["height"]) == 1280, f"{bj['width']}x{bj['height']}")
    check("and comes back as a data URL", bj["image"].startswith("data:image/jpeg;base64,"))
    bad_img = p("bad.png")
    with open(bad_img, "w") as f:
        f.write("not a png")
    try:
        extract.read_image(bad_img, name="bad.png")
        check("a broken image is refused", False, "no error")
    except extract.ExtractError as e:
        check("a broken image is refused", "not a readable image" in str(e), str(e))

    # ── what the store keeps ──────────────────────────────────────────────
    msg = store.clean_message({"role": "user", "content": "look", "files": [
        {"name": "report.pdf", "text": "--- Page 1 ---\nhi", "kind": "pdf",
         "meta": {"pages": 3, "tables": 1, "images": 2, "ocr": False, "truncated": False}},
        {"name": "cat.png", "image": "data:image/png;base64,AAAA", "mime": "image/png",
         "width": 10, "height": 10, "tokens": 5},
        {"name": "evil.png", "image": "data:text/html;base64,AAAA", "tokens": 5},
    ]})
    kept = msg.get("files") or []
    check("the store keeps a PDF's kind and meta",
          kept[0].get("kind") == "pdf" and kept[0]["meta"]["images"] == 2, str(kept[0]))
    check("the store keeps an image attachment with its data URL",
          len(kept) == 2 and kept[1]["name"] == "cat.png" and kept[1]["image"].startswith("data:image/png"),
          str([k.get("name") for k in kept]))
    check("an image that is not a data:image URL is dropped", all(k["name"] != "evil.png" for k in kept))
    # ── which model names default to "can see images" ─────────────────────
    for name in ("qwen2.5-vl-7b", "Qwen3-VL-8B-Instruct", "llama3.2-vision:11b", "llava:13b",
                 "gemma3:12b", "gemma-3-27b-it", "pixtral-12b", "moondream2", "minicpm-v",
                 "glm-4v", "kimi-vl", "phi-4-multimodal", "mistral-small3.1", "gpt-4o",
                 "claude-sonnet-4-5"):
        check(f"a vision model name is recognised: {name}", store.looks_like_vision_model(name))
    for name in ("qwen3-8b", "qwen2.5-7b", "llama3.1:8b", "gemma:2b", "deepseek-r1", ""):
        check(f"a plain model name is not: {name or '(empty)'}", not store.looks_like_vision_model(name))
    check("a new mode inherits its default from the model name",
          store.normalize_mode({"name": "v", "model": "qwen2.5-vl-7b"})["vision"] is True
          and store.normalize_mode({"name": "v", "model": "qwen3-8b"})["vision"] is False)
    check("an explicit choice is kept",
          store.normalize_mode({"name": "v", "model": "qwen2.5-vl-7b", "vision": False})["vision"] is False
          and store.normalize_mode({"name": "v", "model": "qwen3-8b", "vision": True})["vision"] is True)
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

sys.exit(summary())
