# SPDX-License-Identifier: AGPL-3.0-or-later
"""The native picker: one panel for files and folders, and what the app does with it.

Only paths the dialog returns are ever opened, so these tests drive the Api
class with a fake panel function and check the file handling around it.
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, summary  # noqa: E402

sys.path.insert(0, PROJECT)

base = tempfile.mkdtemp(prefix="lilchat-picker-")
root = os.path.join(base, "notes")
os.makedirs(root)
keep = os.path.join(root, "keep.md")
with open(keep, "w", encoding="utf-8") as f:
    f.write("# kept\n\nhello\n")
broken = os.path.join(root, "broken.pdf")
with open(broken, "wb") as f:
    f.write(b"%PDF-1.4")
# A real image-only PDF: it must come back as "scanned", not as text.
import pymupdf  # noqa: E402
_scan = pymupdf.open()
_pg = _scan.new_page()
_pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), False)
_pix.clear_with(255)
_pg.insert_image(_pg.rect, pixmap=_pix)
scan = os.path.join(root, "scan.pdf")
_scan.save(scan)
_scan.close()
loose = os.path.join(base, "loose.txt")
with open(loose, "w", encoding="utf-8") as f:
    f.write("a loose line\n")
more = os.path.join(base, "more")
os.makedirs(more)
with open(os.path.join(more, "extra.txt"), "w", encoding="utf-8") as f:
    f.write("extra\n")

import app  # noqa: E402
import proxy  # noqa: E402
from webview.util import parse_file_type  # noqa: E402

api = app.Api()

try:
    app.mixed_open_panel = lambda: [loose, keep, broken, scan]
    out = api.pick_any()
    check("pick_any reads the text files",
          sorted(f["name"] for f in out["files"]) == ["keep.md", "loose.txt"],
          str([f["name"] for f in out["files"]]))
    check("pick_any reports the one it cannot read",
          [s["name"] for s in out["skipped"]] == ["broken.pdf"], str(out["skipped"]))
    check("a scan picked directly is held for the OCR question",
          [f["name"] for f in out["pendingOcr"]] == ["scan.pdf"], str(out["pendingOcr"]))
    check("pick_any is not marked cancelled", out.get("cancelled") is False,
          str(out.get("cancelled")))
    check("no folder picked leaves folder empty", out.get("folder") is None,
          str(out.get("folder")))

    app.mixed_open_panel = lambda: None
    out = api.pick_any()
    check("cancelling returns nothing and says so",
          out["files"] == [] and out.get("folder") is None and out.get("cancelled") is True,
          str(out))

    app.mixed_open_panel = lambda: [root]
    out = api.pick_any()
    check("a picked folder is listed for review, not attached",
          out["files"] == [] and out["folder"] is not None, str(out["files"]))
    check("the folder list holds the readable files inside",
          [f["name"] for f in out["folder"]["files"]] == ["keep.md"],
          str([f["name"] for f in out["folder"]["files"]]))
    check("the folder list says why the scan was left out",
          any(s["name"] == "scan.pdf" and "scanned PDF" in s["reason"]
              for s in out["folder"]["skipped"]), str(out["folder"]["skipped"]))

    app.mixed_open_panel = lambda: [loose, root]
    out = api.pick_any()
    check("files and a folder in one pick both come back",
          [f["name"] for f in out["files"]] == ["loose.txt"]
          and [f["name"] for f in out["folder"]["files"]] == ["keep.md"], str(out))

    app.mixed_open_panel = lambda: [root, more]
    out = api.pick_any()
    folder = out["folder"] or {}
    check("two folders merge into one review list",
          folder.get("root") == "2 folders"
          and [f["name"] for f in folder.get("files", [])] == ["notes/keep.md", "more/extra.txt"],
          str(folder.get("files")))

    # ── the dialogs themselves ────────────────────────────────────────────
    with open(os.path.join(PROJECT, "app.py"), encoding="utf-8") as f:
        src = f.read()
    check("the native panel allows files and folders together",
          "setCanChooseFiles_(True)" in src and "setCanChooseDirectories_(True)" in src
          and "setAllowsMultipleSelection_(True)" in src)
    check("no picker is left on pywebview's either-or dialogs",
          "FileDialog.OPEN" not in src and "FileDialog.FOLDER" not in src)
    # pywebview validates every filter string before opening the dialog and
    # raises on a bad one; the page sees that as the menu item doing nothing.
    for flt in app.SAVE_FILE_TYPES:
        try:
            parse_file_type(flt)
            ok, why = True, ""
        except ValueError as e:
            ok, why = False, str(e)
        check(f"the save dialog's filter passes pywebview's validator: {flt}", ok, why)

    with open(os.path.join(PROJECT, "chat.html"), encoding="utf-8") as f:
        page = f.read()
    check("the + menu offers one entry for files and folders",
          'data-attach="any"' in page and "Files or folders…" in page)
    check("the page calls the one native picker", "await api.pick_any()" in page)
    check("the browser keeps its two entries",
          'data-attach="files"' in page and 'data-attach="folder"' in page)

    # ── /fetch refuses private targets for other devices ──────────────────
    check("loopback is private", proxy.is_private_target("http://127.0.0.1:8889/"))
    check("localhost is private", proxy.is_private_target("http://localhost:8889/"))
    check("LAN addresses are private", proxy.is_private_target("http://192.168.1.10/x"))
    check("link-local is private", proxy.is_private_target("http://169.254.1.1/"))
    check("mDNS names are private", proxy.is_private_target("http://macmini.local/"))
    check("public addresses are allowed", not proxy.is_private_target("https://www.bls.gov/cpi/"))
    check("public names are allowed", not proxy.is_private_target("https://example.com/a"))
finally:
    shutil.rmtree(base, ignore_errors=True)

sys.exit(summary())
