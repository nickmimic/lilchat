# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading files the user picked — nothing else.

lilchat has no file-read API. The only way a file gets in is the native picker
in app.py (or a browser file input on a LAN client, which posts the chosen
bytes to /api/extract); this module turns those into chat attachments with
hard limits, and reports what it skipped and why. A file outside the user's
selection is never opened.

What can come in:
  * text and code files, as UTF-8, byte for byte (as before);
  * PDFs, .docx and .doc through extract.py — text, tables as Markdown,
    pictures noted as excluded; a PDF with no text layer comes back as a
    pending OCR item, and read_ocr() reads it page by page with Vision;
  * pictures (PNG, JPEG, WebP, GIF, BMP, TIFF) as image attachments.
"""
from __future__ import annotations

import os
import threading

import extract

MAX_FILE_BYTES = 8_000_000      # one text file (read up to here, then cut to the limit)
MAX_DOC_BYTES = 20_000_000      # one PDF / Word file (raw bytes)
MAX_IMAGE_FILE_BYTES = 25_000_000   # one picture before re-encoding
MAX_FILES = 20                  # per message
MAX_IMAGES = 8                  # pictures per message (including PDF pages)
MAX_IMAGE_TOTAL_CHARS = 12_000_000  # all image data URLs of one message
MAX_TOTAL_CHARS = 30_000        # default per message; the setting can raise it
MAX_FOLDER_DEPTH = 3            # folders are reviewed three levels deep


def doc_char_limit() -> int:
    """The character limit for one message's document text: the setting
    (Settings → Chats → Most document text per message), 30,000 by default."""
    try:
        import store
        return max(1, int(store.max_doc_chars()))
    except Exception:                    # no data dir yet, e.g. an import in tests
        return MAX_TOTAL_CHARS

TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".text", ".rst", ".org",
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rb", ".go", ".rs",
    ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".swift", ".m",
    ".php", ".pl", ".lua", ".r", ".jl", ".sh", ".bash", ".zsh", ".fish",
    ".sql", ".css", ".scss", ".sass", ".less", ".html", ".htm", ".xml",
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".csv", ".tsv", ".log", ".env", ".gitignore", ".dockerfile",
    ".tex", ".bib", ".diff", ".patch", ".graphql", ".proto", ".vue", ".svelte",
}

DOC_EXTS = extract.DOC_EXTS          # .pdf .doc .docx
IMAGE_EXTS = extract.IMAGE_EXTS      # .png .jpg .jpeg .webp .gif .bmp .tif .tiff

SKIP_DIRS = {
    "node_modules", ".git", ".svn", ".hg", "__pycache__", ".venv", "venv",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build", ".next", ".cache",
    "Library", "Applications", "System", ".Trash",
}

# Everything that is neither text, nor a document we read, nor a picture we
# can attach. (PDF, Word and the image types above are handled before this.)
BINARY_EXTS = {
    ".xls", ".xlsx", ".ppt", ".pptx", ".rtf", ".pages", ".numbers", ".key",
    ".odt", ".heic", ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".ico",
    ".icns", ".svgz", ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg",
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".dmg", ".pkg", ".exe", ".bin",
    ".so", ".dylib", ".o", ".a", ".class", ".jar", ".pyc", ".db", ".sqlite",
    ".woff", ".woff2", ".ttf", ".otf", ".sketch", ".fig", ".psd", ".ai",
}


def _ext(path: str) -> str:
    base = os.path.basename(path).lower()
    if base in ("dockerfile", "makefile", "readme"):
        return "." + base
    return os.path.splitext(base)[1]


def skip_reason(path: str, size: int | None = None) -> str | None:
    """Why this path cannot become an attachment, or None if it can.

    `size` is for callers that already know the size of bytes in memory
    (the browser path); a path is stat-ed here.
    """
    name = os.path.basename(path)
    if name.startswith("."):
        return "hidden file"
    ext = _ext(path)
    if ext in DOC_EXTS or ext in IMAGE_EXTS:
        if size is None:
            try:
                size = os.path.getsize(path)
            except OSError as e:
                return f"cannot read it ({e.strerror or e})"
        if size == 0:
            return "empty file"
        limit = MAX_DOC_BYTES if ext in DOC_EXTS else MAX_IMAGE_FILE_BYTES
        if size > limit:
            return f"larger than {limit // 1_000_000} MB"
        return None
    if ext in BINARY_EXTS:
        return f"{ext} files are not supported yet"
    if ext not in TEXT_EXTS:
        return "not a text file"
    if size is None:
        try:
            size = os.path.getsize(path)
        except OSError as e:
            return f"cannot read it ({e.strerror or e})"
    if size > MAX_FILE_BYTES:
        return f"larger than {MAX_FILE_BYTES // 1_000_000} MB"
    if size == 0:
        return "empty file"
    return None


def _read_text(path: str, limit: int | None = None) -> tuple[dict | None, str | None]:
    limit = limit or doc_char_limit()
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        return None, f"cannot read it ({e.strerror or e})"
    if len(raw) > MAX_FILE_BYTES:
        return None, f"larger than {MAX_FILE_BYTES // 1_000_000} MB"
    text = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n")
    if "\x00" in text:
        return None, "looks binary"
    truncated = len(text) > limit
    if truncated:
        note = f"\n\n[stopped at the {limit:,}-character limit]"
        text = text[:limit - len(note)] + note
    return {
        "name": os.path.basename(path),
        "path": path,
        "chars": len(text),
        "tokens": max(1, round(len(text) / 4)),
        "text": text,
        **({"meta": {"truncated": True}} if truncated else {}),
    }, None


def read_item(path: str, max_chars: int | None = None):
    """(item, None) or (None, reason). Never raises.

    An item is a text attachment, an image attachment, or a pending OCR
    marker ({"needsOcr": True, "pages": N, ...}) for a scanned PDF.
    """
    max_chars = max_chars or doc_char_limit()
    reason = skip_reason(path)
    if reason:
        return None, reason
    ext = _ext(path)
    name = os.path.basename(path)
    if ext in DOC_EXTS or ext in IMAGE_EXTS:
        try:
            item = extract.read_document(ext, path=path, name=name, limit=max_chars)
        except extract.ExtractError as e:
            return None, str(e)
        if item.get("needsOcr"):
            item["name"] = name
            item["path"] = path
            return item, None
        if ext in IMAGE_EXTS:
            item["kind"] = "image"
        # The path the picker handed over: the page passes it back to the
        # bridge for a PDF's picture pages or a Word file's pictures. It is
        # never written into a chat (the page saves only text and meta).
        item["path"] = path
        return item, None
    return _read_text(path, limit=max_chars)


def _empty_result() -> dict:
    return {"files": [], "skipped": [], "pendingOcr": [], "chars": 0, "tokens": 0}


def _account(result: dict, item: dict, max_chars: int, counts: dict) -> None:
    """Add one ready item to a result, enforcing the per-message caps."""
    if item.get("image"):
        if counts["images"] >= MAX_IMAGES:
            result["skipped"].append({"name": item["name"], "reason": f"only {MAX_IMAGES} images at a time"})
            return
        if counts["image_chars"] + len(item["image"]) > MAX_IMAGE_TOTAL_CHARS:
            result["skipped"].append({"name": item["name"], "reason": "over the image size limit for one message"})
            return
        if len(result["files"]) >= MAX_FILES:
            result["skipped"].append({"name": item["name"], "reason": f"only {MAX_FILES} files at a time"})
            return
        counts["images"] += 1
        counts["image_chars"] += len(item["image"])
        result["files"].append(item)
        result["tokens"] += item.get("tokens") or 0
        return
    if len(result["files"]) >= MAX_FILES:
        result["skipped"].append({"name": item["name"], "reason": f"only {MAX_FILES} files at a time"})
        return
    # A document cut at the limit carries a one-line note in its text, so it
    # can run a few dozen characters past max_chars; that is still "at the limit".
    headroom = 200 if (item.get("meta") or {}).get("truncated") else 0
    if result["chars"] + item["chars"] > max_chars + headroom:
        result["skipped"].append({"name": item["name"],
                                  "reason": f"over the {max_chars:,} character limit for one message"})
        return
    result["chars"] += item["chars"]
    result["tokens"] += item["tokens"]
    result["files"].append(item)


def gather(paths: list[str], max_files: int = MAX_FILES,
           max_chars: int | None = None) -> dict:
    """Turn a picker selection into attachments, pending scans and skips."""
    max_chars = max_chars or doc_char_limit()
    result = _empty_result()
    counts = {"images": 0, "image_chars": 0}
    for path in paths or []:
        item, reason = read_item(path, max_chars=max_chars)
        if reason or item is None:
            result["skipped"].append({"name": os.path.basename(path), "reason": reason or "unreadable"})
            continue
        if item.get("needsOcr"):
            result["pendingOcr"].append(item)
            continue
        _account(result, item, max_chars, counts)
    result["tokens"] = result["tokens"] if result["files"] else 0
    return result


def read_named(name: str, data: bytes | None = None, path: str | None = None,
               max_chars: int | None = None) -> dict:
    """Extract one document the browser posted (or a path), as a gather() result."""
    max_chars = max_chars or doc_char_limit()
    result = _empty_result()
    base = os.path.basename(name or "")
    ext = _ext(base)
    if not base or base.startswith("."):
        result["skipped"].append({"name": base or "file", "reason": "hidden file"})
        return result
    if ext not in DOC_EXTS and ext not in IMAGE_EXTS:
        result["skipped"].append({"name": base, "reason": "not a document lilchat reads from the browser"})
        return result
    size = len(data) if data is not None else None
    if size is not None:
        if size == 0:
            result["skipped"].append({"name": base, "reason": "empty file"})
            return result
        limit = MAX_DOC_BYTES if ext in DOC_EXTS else MAX_IMAGE_FILE_BYTES
        if size > limit:
            result["skipped"].append({"name": base, "reason": f"larger than {limit // 1_000_000} MB"})
            return result
    try:
        item = extract.read_document(ext, path=path, data=data, name=base, limit=max_chars)
    except extract.ExtractError as e:
        result["skipped"].append({"name": base, "reason": str(e)})
        return result
    if item.get("needsOcr"):
        item["name"] = base
        if path:
            item["path"] = path
        result["pendingOcr"].append(item)
        return result
    if ext in IMAGE_EXTS:
        item["kind"] = "image"
    _account(result, item, max_chars, {"images": 0, "image_chars": 0})
    return result


# ── OCR of a scanned PDF, with progress for the busy bar ─────────────────
# One scan at a time (the overlay blocks the UI anyway). proxy.py's
# /api/ocr-progress streams these fields to the page; the page never polls.
_ocr_cond = threading.Condition()
_ocr = {"active": False, "done": 0, "total": 0, "name": "", "error": ""}


def ocr_start(name: str, total: int) -> None:
    with _ocr_cond:
        _ocr.update(active=True, done=0, total=int(total), name=name, error="")
        _ocr_cond.notify_all()


def ocr_step(done: int) -> None:
    with _ocr_cond:
        _ocr["done"] = int(done)
        _ocr_cond.notify_all()


def ocr_finish(error: str = "") -> None:
    with _ocr_cond:
        _ocr.update(active=False, error=error)
        _ocr_cond.notify_all()


def ocr_snapshot() -> dict:
    with _ocr_cond:
        return dict(_ocr)


def wait_ocr_change(timeout: float) -> None:
    with _ocr_cond:
        _ocr_cond.wait(timeout)


def _ocr_result(name: str, run) -> dict:
    result = _empty_result()
    try:
        item = run()
    except extract.ExtractError as e:
        ocr_finish(str(e))
        result["skipped"].append({"name": name, "reason": str(e)})
        return result
    except Exception as e:                        # noqa: BLE001
        ocr_finish(str(e))
        result["skipped"].append({"name": name, "reason": f"OCR failed ({e})"})
        return result
    ocr_finish()
    if item is None:
        result["skipped"].append({"name": name, "reason": "nothing to read"})
        return result
    _account(result, item, MAX_TOTAL_CHARS, {"images": 0, "image_chars": 0})
    return result


def read_ocr(path: str | None = None, data: bytes | None = None,
             name: str = "") -> dict:
    """Read a scanned PDF with Vision OCR, keeping ocr_snapshot() up to date."""
    name = name or os.path.basename(path or "document.pdf")

    def run():
        total = extract.pdf_page_count(path=path, data=data)
        ocr_start(name, total)
        return extract.ocr_pdf(path=path, data=data, name=name, limit=doc_char_limit(),
                               progress=lambda done, _total: ocr_step(done))

    return _ocr_result(name, run)


def read_pdf_pages(path: str | None = None, data: bytes | None = None,
                   name: str = "", pages=None) -> dict:
    """Render page pictures for a PDF; returns {"images": [...]} or {"error": ...}."""
    try:
        images = extract.render_pdf_pages(path=path, data=data, name=name, pages=pages)
    except extract.ExtractError as e:
        return {"images": [], "error": str(e)}
    except Exception as e:                        # noqa: BLE001
        return {"images": [], "error": f"could not render the pages ({e})"}
    return {"images": images}


def read_docx_pictures(path: str | None = None, data: bytes | None = None,
                       name: str = "") -> dict:
    """A Word file's pictures as attachments of their own (vision modes)."""
    try:
        images = extract.docx_images(path=path, data=data, name=name, limit=MAX_IMAGES)
    except extract.ExtractError as e:
        return {"images": [], "error": str(e)}
    except Exception as e:                        # noqa: BLE001
        return {"images": [], "error": f"could not read the pictures ({e})"}
    return {"images": images}


def walk_folder(root: str, max_depth: int = MAX_FOLDER_DEPTH) -> dict:
    """List the files in a folder lilchat can read, three levels deep.

    Scanned PDFs are listed as skipped here: OCR needs the confirmation and
    progress sheet that attaching the PDF itself gives them.
    """
    files: list[dict] = []
    skipped: list[dict] = []
    root = os.path.abspath(os.path.expanduser(root))
    base_depth = root.rstrip(os.sep).count(os.sep)
    cut_off = False

    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
        if depth >= max_depth - 1:      # three levels, not four
            dirnames[:] = []
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))

        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            if len(files) >= MAX_FILES:
                cut_off = True
                break
            item, reason = read_item(path)
            if reason or item is None:
                if reason and reason not in ("not a text file", "hidden file"):
                    skipped.append({"name": rel, "reason": reason})
                continue
            if item.get("needsOcr"):
                skipped.append({"name": rel, "reason": "scanned PDF — attach it on its own to read it with OCR"})
                continue
            item["name"] = rel
            files.append(item)
        if cut_off:
            break

    total = sum(f.get("chars") or 0 for f in files)
    text_tokens = max(1, round(total / 4)) if any(f.get("chars") for f in files) else 0
    image_tokens = sum(f.get("tokens") or 0 for f in files if f.get("image"))
    return {"root": root, "files": files, "skipped": skipped,
            "chars": total, "tokens": text_tokens + image_tokens, "cut_off": cut_off}
