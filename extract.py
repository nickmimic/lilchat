# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading the documents a user picked: PDF, Word, pictures.

attachments.py decides *whether* a picked path may be read; this module does
the reading. Nothing here writes to disk, opens a URL, or touches a path the
user did not choose in a dialog. Every reader returns plain data and turns a
bad file into an ExtractError with a sentence a person can act on.

    PDF     PyMuPDF: text layer, tables as Markdown, page markers, a note
            wherever a picture was left out, and page pictures for a vision
            model. No text layer at all -> needsOcr, and ocr_pdf() reads the
            pages with Apple's Vision framework.
    .docx   Word's own XML (zipfile + ElementTree): headings, bold/italic,
            lists, tables as Markdown, links; pictures as [image] markers.
    .doc    /usr/bin/textutil, then its tab-bullets tidied; layout and
            pictures are not kept, and the text says so.
    images  re-encoded to a JPEG (or PNG) no larger than 1280 px on the long
            edge, so a chat file and a request stay a sensible size.
"""
from __future__ import annotations

import base64
import io
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

MAX_TEXT_CHARS = 30_000          # per attachment, the cap the composer shows
MAX_IMAGE_EDGE = 1280            # long edge, pixels
MAX_PAGE_IMAGES = 8              # page pictures per PDF, per request
MAX_IMAGE_CHARS = 6_000_000      # one image as a data URL
OCR_DPI = 160                    # ~1 s per A4 page with Vision
JPEG_QUALITY = 85

DOC_EXTS = {".pdf", ".doc", ".docx"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}

IMAGE_MIMES = {
    ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
    ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
}


class ExtractError(Exception):
    """A picked file that cannot become an attachment, with a plain reason."""


def image_tokens(width: int, height: int) -> int:
    """Roughly what a vision model charges for a picture: 28x28 px patches."""
    if width <= 0 or height <= 0:
        return 1
    return max(1, round(width * height / 784))


def _data_url(mime: str, raw: bytes) -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


# ── pictures ─────────────────────────────────────────────────────────────
def read_image(path: str | None = None, data: bytes | None = None,
               name: str = "") -> dict:
    """A picture as an image item: data URL, size, token estimate."""
    import pymupdf
    ext = os.path.splitext(name)[1].lower()
    png_like = ext == ".png"
    try:
        pm = pymupdf.Pixmap(path) if data is None else pymupdf.Pixmap(data)
    except Exception:
        raise ExtractError("not a readable image")
    w, h = pm.width, pm.height
    if w <= 0 or h <= 0:
        raise ExtractError("not a readable image")
    # Draw it onto a white page and render that: transparency comes out white,
    # orientation is honoured, and the zoom gives an exact scaled size.
    try:
        doc = pymupdf.open()
        page = doc.new_page(width=w, height=h)
        if data is None:
            page.insert_image(page.rect, filename=path)
        else:
            page.insert_image(page.rect, stream=data)
        zoom = min(1.0, MAX_IMAGE_EDGE / max(w, h))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        doc.close()
    except Exception:
        raise ExtractError("could not decode the image")
    if png_like:
        raw, mime = pix.tobytes("png"), "image/png"
        if len(raw) > MAX_IMAGE_CHARS * 3 // 4:
            raw, mime = pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY), "image/jpeg"
    else:
        raw, mime = pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY), "image/jpeg"
    url = _data_url(mime, raw)
    if len(url) > MAX_IMAGE_CHARS:
        return _shrink_image(path, data, name, 0.75)
    return {
        "name": name or os.path.basename(path or "image"),
        "image": url, "mime": mime,
        "width": pix.width, "height": pix.height,
        "chars": 0, "tokens": image_tokens(pix.width, pix.height),
    }


def _shrink_image(path, data, name, scale):
    """Re-encode at a fraction of the size — only used when a huge image
    still sits over the data-URL cap after the first pass."""
    import pymupdf
    pm = pymupdf.Pixmap(path) if data is None else pymupdf.Pixmap(data)
    doc = pymupdf.open()
    page = doc.new_page(width=pm.width, height=pm.height)
    if data is None:
        page.insert_image(page.rect, filename=path)
    else:
        page.insert_image(page.rect, stream=data)
    zoom = min(1.0, MAX_IMAGE_EDGE / max(pm.width, pm.height)) * scale
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    doc.close()
    raw = pix.tobytes("jpeg", jpg_quality=70)
    url = _data_url("image/jpeg", raw)
    if len(url) > MAX_IMAGE_CHARS:
        raise ExtractError("the image is too large to attach (over 6 MB)")
    return {
        "name": name, "image": url, "mime": "image/jpeg",
        "width": pix.width, "height": pix.height,
        "chars": 0, "tokens": image_tokens(pix.width, pix.height),
    }


# ── PDF ──────────────────────────────────────────────────────────────────
def _open_pdf(path=None, data=None):
    import pymupdf
    try:
        if data is None:
            doc = pymupdf.open(path, filetype="pdf")
        else:
            doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise ExtractError("not a readable PDF")
    if getattr(doc, "needs_pass", False):
        doc.close()
        raise ExtractError("this PDF is password-protected")
    if doc.page_count == 0:
        doc.close()
        raise ExtractError("this PDF has no pages")
    return doc


def _good_table(t) -> bool:
    try:
        rows = t.extract()
    except Exception:
        return False
    if not rows or len(rows) < 2 or max(len(r) for r in rows) < 2:
        return False
    filled = sum(1 for r in rows for c in r if c and str(c).strip())
    return filled >= 2


def _pdf_page(page) -> tuple[str, int, int]:
    """One page: (text, tables converted, pictures left out).

    Tables are swapped for Markdown in place of their text: every text block
    whose centre falls inside a table's box is dropped, and the table's
    Markdown takes its place in reading order (by top coordinate).
    """
    pieces: list[tuple[float, int, str]] = []
    rects = []
    tables = 0
    try:
        found = page.find_tables()
        candidates = list(getattr(found, "tables", []) or [])
    except Exception as e:                        # noqa: BLE001
        import traceback
        print(f"lilchat: table detection failed: {e!r}\n{traceback.format_exc()}",
              file=sys.stderr, flush=True)
        candidates = []
    for t in candidates:
        if not _good_table(t):
            continue
        try:
            md = t.to_markdown().strip()
        except Exception:
            continue
        if md.count("\n") < 2:
            continue
        r = pymupdf_rect(t.bbox)
        rects.append(r)
        pieces.append((r.y0, len(pieces), md))
        tables += 1
    for block in page.get_text("blocks"):
        x0, y0, x1, y1 = block[0], block[1], block[2], block[3]
        text = str(block[4] if len(block) > 4 else "").strip()
        if not text:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(r.x0 - 1 <= cx <= r.x1 + 1 and r.y0 - 1 <= cy <= r.y1 + 1 for r in rects):
            continue
        pieces.append((y0, len(pieces), text))
    pieces.sort(key=lambda p: (round(p[0], 1), p[1]))
    text = "\n\n".join(p[2] for p in pieces)
    n_images = len(page.get_images(full=True))
    if n_images:
        one = n_images == 1
        text += ("\n\n[" + (f"1 image on this page was excluded — text only" if one
                           else f"{n_images} images on this page were excluded — text only") + "]")
    return text, tables, n_images


def pymupdf_rect(bbox):
    import pymupdf
    return pymupdf.Rect(bbox)


def read_pdf(path=None, data=None, name="", limit: int = MAX_TEXT_CHARS) -> dict:
    """PDF -> item, or {"needsOcr": True, ...} when no page has a text layer."""
    doc = _open_pdf(path, data)
    try:
        pages = doc.page_count
        image_pages = [i + 1 for i in range(pages) if doc[i].get_images(full=True)]
        has_text = any(doc[i].get_text("text").strip() for i in range(pages))
        if not has_text:
            return {"needsOcr": True, "pages": pages,
                    "imagePages": image_pages[:40], "name": name}
        blocks: list[str] = []
        used = 0
        tables = images = 0
        truncated = False
        for i in range(pages):
            body, ntab, nimg = _pdf_page(doc[i])
            tables += ntab
            images += nimg
            if not body.strip():
                body = "[no text on this page]"
            block = f"--- Page {i + 1} ---\n{body}"
            if used + len(block) + 2 > limit:
                truncated = True
                blocks.append(f"[stopped at the {limit:,}-character limit — page {i + 1} of {pages} was next]")
                break
            blocks.append(block)
            used += len(block) + 2
        text = "\n\n".join(blocks)
        meta = {"pages": pages, "tables": tables, "images": images,
                "ocr": False, "truncated": truncated}
        if image_pages:
            meta["imagePages"] = image_pages[:40]
        return {
            "name": name, "text": text, "chars": len(text),
            "tokens": max(1, round(len(text) / 4)),
            "kind": "pdf", "meta": meta,
        }
    finally:
        doc.close()


def pdf_page_count(path=None, data=None) -> int:
    doc = _open_pdf(path, data)
    try:
        return doc.page_count
    finally:
        doc.close()


def ocr_pdf(path=None, data=None, name="", progress=None,
            limit: int = MAX_TEXT_CHARS) -> dict:
    """Read every page with Vision OCR (pages that do have text are used as is).

    progress(done, total) is called after each page.
    """
    import pymupdf
    doc = _open_pdf(path, data)
    try:
        pages = doc.page_count
        blocks: list[str] = []
        used = 0
        truncated = False
        for i in range(pages):
            page = doc[i]
            text = page.get_text("text").strip()
            if not text:
                pix = page.get_pixmap(dpi=OCR_DPI, alpha=False)
                text = _ocr_png(pix.tobytes("png"))
            if not text.strip():
                text = "[no text found on this page]"
            block = f"--- Page {i + 1} ---\n{text}"
            if used + len(block) + 2 > limit:
                truncated = True
                blocks.append(f"[stopped at the {limit:,}-character limit — page {i + 1} of {pages} was next]")
                if progress:
                    progress(pages, pages)
                break
            blocks.append(block)
            used += len(block) + 2
            if progress:
                progress(i + 1, pages)
        text = "\n\n".join(blocks)
        return {
            "name": name, "text": text, "chars": len(text),
            "tokens": max(1, round(len(text) / 4)),
            "kind": "pdf",
            "meta": {"pages": pages, "tables": 0, "images": 0, "ocr": True,
                     "truncated": truncated},
        }
    finally:
        doc.close()


def _ocr_png(png_bytes: bytes) -> str:
    """Lines of text in a PNG, top to bottom, through Apple's Vision."""
    try:
        import Quartz
        import Vision
        from Foundation import NSData
    except Exception:
        raise ExtractError("OCR is not available on this Mac")
    try:
        data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
        source = Quartz.CGImageSourceCreateWithData(data, None)
        if source is None:
            raise ExtractError("could not read the page image")
        image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(0)          # VNRequestTextRecognitionLevelAccurate
        request.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
        ok, err = handler.performRequests_error_([request], None)
        observations = request.results() or []
    except ExtractError:
        raise
    except Exception as e:                        # noqa: BLE001
        raise ExtractError(f"OCR failed ({e})")
    if not ok:
        raise ExtractError(f"OCR failed ({err})")
    items = []
    for obs in observations:
        candidates = obs.topCandidates_(1)
        if not candidates or len(candidates) == 0:
            continue
        box = obs.boundingBox()
        top = 1.0 - float(box.origin.y + box.size.height)
        items.append((top, float(box.origin.x), str(candidates[0].string())))
    items.sort()
    rows: list[tuple[float, list[tuple[float, str]]]] = []
    for top, x, s in items:
        if rows and abs(top - rows[-1][0]) <= 0.015:
            rows[-1][1].append((x, s))
        else:
            rows.append((top, [(x, s)]))
    return "\n".join(" ".join(s for _, s in sorted(row)) for _, row in rows if row)


def render_pdf_pages(path=None, data=None, name="", pages=None,
                     limit: int = MAX_PAGE_IMAGES) -> list[dict]:
    """Chosen pages as JPEG pictures, for a vision model."""
    import pymupdf
    doc = _open_pdf(path, data)
    out: list[dict] = []
    try:
        total = doc.page_count
        wanted = []
        for p in pages or []:
            try:
                n = int(p)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= total and n not in wanted:
                wanted.append(n)
        for n in wanted[:limit]:
            page = doc[n - 1]
            w, h = page.rect.width, page.rect.height
            zoom = max(0.5, min(3.0, MAX_IMAGE_EDGE / max(w, h)))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            raw = pix.tobytes("jpeg", jpg_quality=82)
            url = _data_url("image/jpeg", raw)
            if len(url) > MAX_IMAGE_CHARS:
                raw = pix.tobytes("jpeg", jpg_quality=60)
                url = _data_url("image/jpeg", raw)
            base = os.path.splitext(name)[0] if name else "PDF"
            out.append({
                "name": f"{base} — page {n}", "image": url, "mime": "image/jpeg",
                "width": pix.width, "height": pix.height,
                "tokens": image_tokens(pix.width, pix.height),
                "fromPage": n,
            })
        return out
    finally:
        doc.close()


# ── Word: .docx ──────────────────────────────────────────────────────────
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _docx_styles(z: zipfile.ZipFile) -> dict:
    out: dict[str, tuple[str, int | None]] = {}
    if "word/styles.xml" not in z.namelist():
        return out
    try:
        root = ET.fromstring(z.read("word/styles.xml"))
    except ET.ParseError:
        return out
    for s in root.findall(W + "style"):
        sid = s.get(W + "styleId") or ""
        name_el = s.find(W + "name")
        name = (name_el.get(W + "val") if name_el is not None else "") or ""
        level = None
        ppr = s.find(W + "pPr")
        if ppr is not None:
            ol = ppr.find(W + "outlineLvl")
            if ol is not None:
                try:
                    level = int(ol.get(W + "val")) + 1
                except (TypeError, ValueError):
                    pass
        out[sid] = (name, level)
    return out


def _docx_numbering(z: zipfile.ZipFile) -> dict:
    """numId -> {ilvl: numFmt} so numbered lists come out numbered."""
    out: dict[str, dict[int, str]] = {}
    if "word/numbering.xml" not in z.namelist():
        return out
    try:
        root = ET.fromstring(z.read("word/numbering.xml"))
    except ET.ParseError:
        return out
    abstract: dict[str, dict[int, str]] = {}
    for an in root.findall(W + "abstractNum"):
        aid = an.get(W + "abstractNumId") or ""
        levels: dict[int, str] = {}
        for lvl in an.findall(W + "lvl"):
            try:
                il = int(lvl.get(W + "ilvl") or 0)
            except (TypeError, ValueError):
                continue
            fmt_el = lvl.find(W + "numFmt")
            levels[il] = (fmt_el.get(W + "val") if fmt_el is not None else "") or "bullet"
        abstract[aid] = levels
    for num in root.findall(W + "num"):
        nid = num.get(W + "numId") or ""
        ref = num.find(W + "abstractNumId")
        aid = (ref.get(W + "val") if ref is not None else "") or ""
        if aid in abstract:
            out[nid] = abstract[aid]
    return out


def _docx_rels(z: zipfile.ZipFile) -> dict:
    out: dict[str, str] = {}
    if "word/_rels/document.xml.rels" not in z.namelist():
        return out
    try:
        root = ET.fromstring(z.read("word/_rels/document.xml.rels"))
    except ET.ParseError:
        return out
    for rel in root:
        rid = rel.get("Id") or ""
        target = rel.get("Target") or ""
        if rid and target.startswith(("http://", "https://")):
            out[rid] = target
    return out


def _docx_run(run, links: dict) -> tuple[str, int]:
    """Text of a w:r as inline Markdown, plus how many pictures it holds."""
    rpr = run.find(W + "rPr")
    bold = italic = False
    if rpr is not None:
        b = rpr.find(W + "b")
        i = rpr.find(W + "i")
        bold = b is not None and (b.get(W + "val") or "").lower() not in ("0", "false", "none")
        italic = i is not None and (i.get(W + "val") or "").lower() not in ("0", "false", "none")
    chunks: list[str] = []
    images = 0
    for c in run:
        if c.tag == W + "t":
            chunks.append(c.text or "")
        elif c.tag == W + "tab":
            chunks.append("\t")
        elif c.tag in (W + "br", W + "cr"):
            chunks.append("\n")
        elif c.tag == W + "noBreakHyphen":
            chunks.append("-")
        elif c.tag in (W + "drawing", W + "pict"):
            images += 1
            chunks.append("[image]")
    text = "".join(chunks)
    if text and (bold or italic) and text.strip():
        stripped = text.strip()
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        if bold and italic:
            stripped = f"***{stripped}***"
        elif bold:
            stripped = f"**{stripped}**"
        else:
            stripped = f"*{stripped}*"
        text = lead + stripped + trail
    return text, images


def _docx_inline(el, links: dict) -> tuple[str, int]:
    parts: list[str] = []
    images = 0
    for child in el:
        tag = child.tag
        if tag == W + "r":
            t, n = _docx_run(child, links)
            parts.append(t)
            images += n
        elif tag == W + "hyperlink":
            inner = ""
            n = 0
            for r in child.findall(W + "r"):
                t, k = _docx_run(r, links)
                inner += t
                n += k
            url = links.get(child.get(R + "id") or "")
            parts.append(f"[{inner}]({url})" if (inner.strip() and url) else inner)
            images += n
        elif tag in (W + "ins", W + "smartTag", W + "sdt", W + "sdtContent", W + "fldSimple"):
            t, n = _docx_inline(child, links)
            parts.append(t)
            images += n
    return "".join(parts), images


def _docx_heading(p, styles: dict) -> int:
    ppr = p.find(W + "pPr")
    if ppr is None:
        return 0
    ps = ppr.find(W + "pStyle")
    if ps is not None:
        val = ps.get(W + "val") or ""
        m = re.match(r"(?i)^(?:heading|h|überschrift|titre|título)\s*([1-6])$", val)
        if m:
            return int(m.group(1))
        name, level = styles.get(val, ("", None))
        m = re.match(r"(?i)^(?:heading|h)\s*([1-6])$", name.strip())
        if m:
            return int(m.group(1))
        if name.strip().lower() == "title":
            return 1
        if name.strip().lower() == "subtitle":
            return 2
        if level:
            return level
    ol = ppr.find(W + "outlineLvl")
    if ol is not None:
        try:
            lvl = int(ol.get(W + "val"))
            if 0 <= lvl <= 5:
                return lvl + 1
        except (TypeError, ValueError):
            pass
    return 0


def _docx_table(tbl, links: dict) -> tuple[str, int]:
    rows: list[list[str]] = []
    images = 0
    for tr in tbl.findall(W + "tr"):
        cells: list[str] = []
        for tc in tr.findall(W + "tc"):
            texts: list[str] = []
            for p in tc.findall(W + "p"):
                t, n = _docx_inline(p, links)
                images += n
                t = t.replace("\n", " ").strip()
                if t:
                    texts.append(t)
            for inner in tc.findall(W + "tbl"):      # nested table: flatten
                t, n = _docx_table(inner, links)
                images += n
                if t:
                    texts.append(" ".join(t.split()))
            cells.append(" ".join(texts).replace("|", "\\|"))
        if cells:
            rows.append(cells)
    if not rows:
        return "", images
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |",
           "|" + "|".join(["---"] * width) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out), images


def _docx_blocks(body, styles: dict, numbering: dict, links: dict):
    """Yield (kind, text, images) in document order; kind is 'p', 'item', 'table'."""
    for el in body:
        if el.tag == W + "p":
            level = _docx_heading(el, styles)
            ppr = el.find(W + "pPr")
            num = ppr.find(W + "numPr") if ppr is not None else None
            text, images = _docx_inline(el, links)
            text = text.replace("\r", "")
            if level and text.strip():
                yield ("p", "#" * level + " " + " ".join(text.split()), images)
            elif num is not None and text.strip():
                ilvl = 0
                fmt = "bullet"
                nid_el = num.find(W + "numId")
                il_el = num.find(W + "ilvl")
                if il_el is not None:
                    try:
                        ilvl = max(0, min(4, int(il_el.get(W + "val") or 0)))
                    except (TypeError, ValueError):
                        ilvl = 0
                if nid_el is not None:
                    fmt = numbering.get(nid_el.get(W + "val") or "", {}).get(ilvl, "bullet")
                marker = "- " if fmt in ("bullet", "none", "") else "1. "
                yield ("item", "  " * ilvl + marker + text.strip(), images)
            elif text.strip():
                yield ("p", text.strip(), images)
            # a paragraph holding only a picture already carries "[image]"
        elif el.tag == W + "tbl":
            md, images = _docx_table(el, links)
            if md:
                yield ("table", md, images)
        elif el.tag in (W + "sdt", W + "sdtContent", W + "ins", W + "customXml"):
            yield from _docx_blocks(el, styles, numbering, links)


def read_docx(path: str | None = None, data: bytes | None = None,
              name: str = "", limit: int = MAX_TEXT_CHARS) -> dict:
    """Word .docx -> Markdown-ish text: headings, lists, tables, [image] notes."""
    try:
        z = zipfile.ZipFile(path) if data is None else zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ExtractError("not a readable Word .docx file")
    with z:
        if "word/document.xml" not in z.namelist():
            raise ExtractError("not a readable Word .docx file")
        try:
            root = ET.fromstring(z.read("word/document.xml"))
        except ET.ParseError:
            raise ExtractError("not a readable Word .docx file")
        body = root.find(W + "body")
        if body is None:
            raise ExtractError("this Word file has no body")
        styles = _docx_styles(z)
        numbering = _docx_numbering(z)
        links = _docx_rels(z)
        blocks: list[str] = []
        used = images = 0
        truncated = False
        items: list[str] = []

        def flush_items():
            nonlocal used, items, truncated
            if not items:
                return
            block = "\n".join(items)
            items = []
            if used + len(block) + 2 > limit:
                truncated = True
                return
            blocks.append(block)
            used += len(block) + 2

        for kind, text, n_img in _docx_blocks(body, styles, numbering, links):
            images += n_img
            if truncated:
                continue
            if kind == "item":
                if used + sum(len(i) + 1 for i in items) + len(text) + 1 > limit:
                    flush_items()
                    if used + len(text) + 2 > limit:
                        truncated = True
                        continue
                items.append(text)
            else:
                flush_items()
                if used + len(text) + 2 > limit:
                    truncated = True
                    continue
                blocks.append(text)
                used += len(text) + 2
        flush_items()
        text = "\n\n".join(blocks)
        if truncated:
            text += f"\n\n[stopped at the {limit:,}-character limit]"
        if not text.strip() and not images:
            raise ExtractError("this Word file has no text")
        meta = {"tables": sum(1 for b in blocks if b.startswith("| ")),
                "images": images, "truncated": truncated}
        return {
            "name": name, "text": text, "chars": len(text),
            "tokens": max(1, round(len(text) / 4)),
            "kind": "docx", "meta": meta,
        }


# Picture formats PyMuPDF can decode; EMF/WMF (old Word charts) are left out.
_DOCX_PICTURE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")


def docx_images(path: str | None = None, data: bytes | None = None,
                name: str = "", limit: int = MAX_PAGE_IMAGES) -> list[dict]:
    """The pictures embedded in a .docx, as image items for a vision model.

    They come from the file's image relationships in the order they were
    added to the document; each is decoded and shrunk like any other picture.
    """
    try:
        z = zipfile.ZipFile(path) if data is None else zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ExtractError("not a readable Word .docx file")
    out: list[dict] = []
    with z:
        names = set(z.namelist())
        targets: list[str] = []
        rels_name = "word/_rels/document.xml.rels"
        if rels_name in names:
            try:
                root = ET.fromstring(z.read(rels_name))
            except ET.ParseError:
                root = None
            for rel in (root if root is not None else []):
                if not (rel.get("Type") or "").endswith("/image"):
                    continue
                target = (rel.get("Target") or "").replace("\\", "/")
                if target.startswith("/"):
                    target = target.lstrip("/")
                elif not target.startswith("word/"):
                    target = "word/" + target
                target = os.path.normpath(target).replace(os.sep, "/")
                if target.startswith(".."):
                    continue
                if (target in names and target not in targets
                        and target.lower().endswith(_DOCX_PICTURE_EXTS)):
                    targets.append(target)
        base = os.path.splitext(name)[0] if name else "Word"
        for target in targets:
            if len(out) >= limit:
                break
            try:
                item = read_image(data=z.read(target), name=os.path.basename(target))
            except ExtractError:
                continue                       # EMF/WMF or a picture that will not decode
            item["name"] = f"{base} — picture {len(out) + 1}"
            out.append(item)
    return out


# ── Word: old .doc (and anything else textutil reads) ────────────────────
_TEXUTIL_BULLET = re.compile(r"^\t[•◦▪■●○‣–-]\t")
_TEXUTIL_NUMBER = re.compile(r"^\t(\d+)[.)]\t")


def _tidy_textutil(text: str) -> str:
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = _TEXUTIL_BULLET.sub("- ", line)
        line = _TEXUTIL_NUMBER.sub(lambda m: f"{m.group(1)}. ", line)
        out.append(line)
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def read_doc(path: str | None = None, data: bytes | None = None,
             name: str = "", limit: int = MAX_TEXT_CHARS) -> dict:
    """Old Word .doc through /usr/bin/textutil. Plain text; layout not kept."""
    tmp = None
    target = path
    try:
        # textutil converts anything, including things that are not Word at
        # all (it echoed a text file straight back). Refuse what is not a
        # Word file first: OLE .doc, RTF, or the HTML/XML some tools write.
        try:
            if data is not None:
                head = data[:8]
            else:
                with open(path, "rb") as fh:
                    head = fh.read(8)
        except OSError as e:
            raise ExtractError(f"cannot read it ({e.strerror or e})")
        if not (head.startswith(b"\xd0\xcf\x11\xe0") or head.startswith(b"{\\rtf")
                or head.lstrip().startswith((b"<", b"<?xml"))):
            raise ExtractError("not a readable Word .doc file")
        if data is not None:
            fd, tmp = tempfile.mkstemp(suffix=".doc")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            target = tmp
        try:
            proc = subprocess.run(
                ["/usr/bin/textutil", "-convert", "txt", "-stdout", target],
                capture_output=True, timeout=30, check=False)
        except FileNotFoundError:
            raise ExtractError("textutil is not available on this Mac")
        except subprocess.TimeoutExpired:
            raise ExtractError("Word took too long to convert")
        if proc.returncode != 0:
            raise ExtractError("not a readable Word .doc file")
        text = _tidy_textutil(proc.stdout.decode("utf-8", "replace"))
        if "\x00" in text:
            raise ExtractError("not a readable Word .doc file")
        if not text:
            raise ExtractError("this Word file has no text")
        truncated = len(text) > limit
        if truncated:
            text = text[:limit] + f"\n\n[stopped at the {limit:,}-character limit]"
        text += ("\n\n[The old .doc format was converted to plain text — "
                 "pictures, layout and most formatting were not kept]")
        return {
            "name": name, "text": text, "chars": len(text),
            "tokens": max(1, round(len(text) / 4)),
            "kind": "doc",
            "meta": {"images": 0, "tables": 0, "truncated": truncated, "plain": True},
        }
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ── entry point used by attachments.py ───────────────────────────────────
def read_document(ext: str, path: str | None = None, data: bytes | None = None,
                  name: str = "", limit: int = MAX_TEXT_CHARS) -> dict:
    """Dispatch on the extension. Returns an item, or a needsOcr marker for
    a PDF with no text layer. Raises ExtractError."""
    if ext == ".pdf":
        return read_pdf(path=path, data=data, name=name, limit=limit)
    if ext == ".docx":
        return read_docx(path=path, data=data, name=name, limit=limit)
    if ext == ".doc":
        return read_doc(path=path, data=data, name=name, limit=limit)
    if ext in IMAGE_EXTS:
        item = read_image(path=path, data=data, name=name)
        item["kind"] = "image"
        return item
    raise ExtractError("not a document lilchat can read")
