# SPDX-License-Identifier: AGPL-3.0-or-later
"""The native pickers: what the app does with a dialog result.

Only paths the dialog returns are ever opened, so these tests drive the Api
class with a fake window and check the file handling around it.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, summary  # noqa: E402

sys.path.insert(0, PROJECT)


class FakeWindow:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def create_file_dialog(self, kind, **kwargs):
        self.calls.append((kind, kwargs))
        return self.result


root = tempfile.mkdtemp(prefix="lilchat-picker-")
keep = os.path.join(root, "keep.md")
with open(keep, "w", encoding="utf-8") as f:
    f.write("# kept\n\nhello\n")
binary = os.path.join(root, "scan.pdf")
with open(binary, "wb") as f:
    f.write(b"%PDF-1.4")

import app  # noqa: E402  (needs pywebview, but no window is created)
import proxy  # noqa: E402

api = app.Api()

try:
    api.window = FakeWindow([keep, binary])
    out = api.pick_files()
    check("pick_files returns the text file", [f["name"] for f in out["files"]] == ["keep.md"],
          str(out["files"]))
    check("pick_files reports the skipped one", len(out["skipped"]) == 1, str(out["skipped"]))
    check("pick_files is not marked cancelled", out.get("cancelled") is False, str(out.get("cancelled")))
    import webview
    check("the dialog was asked for files",
          api.window.calls[0][0] == webview.FileDialog.OPEN, str(api.window.calls[0][0]))

    api.window = FakeWindow(None)
    out = api.pick_files()
    check("cancelling returns nothing and says so",
          out["files"] == [] and out.get("cancelled") is True, str(out))

    api.window = FakeWindow([root])
    out = api.pick_folder()
    check("pick_folder walks the folder", any(f["name"] == "keep.md" for f in out["files"]),
          str([f["name"] for f in out["files"]]))
    check("pick_folder uses the folder dialog",
          api.window.calls[-1][0] == webview.FileDialog.FOLDER, str(api.window.calls[-1][0]))

    # ── /fetch refuses private targets for other devices ──────────────────
    check("loopback is private", proxy.is_private_target("http://127.0.0.1:8889/"))
    check("localhost is private", proxy.is_private_target("http://localhost:8889/"))
    check("LAN addresses are private", proxy.is_private_target("http://192.168.1.10/x"))
    check("link-local is private", proxy.is_private_target("http://169.254.1.1/"))
    check("mDNS names are private", proxy.is_private_target("http://macmini.local/"))
    check("public addresses are allowed", not proxy.is_private_target("https://www.bls.gov/cpi/"))
    check("public names are allowed", not proxy.is_private_target("https://example.com/a"))
finally:
    import shutil
    shutil.rmtree(root, ignore_errors=True)

sys.exit(summary())
