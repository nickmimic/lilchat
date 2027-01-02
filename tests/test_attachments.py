# SPDX-License-Identifier: AGPL-3.0-or-later
"""Attachments: only text, only what was picked, with hard caps.

These are the rules the UI promises in its notes: what counts as a text file,
what gets skipped and why, and the ceiling on size, count and total characters.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, fresh_data, summary  # noqa: E402

sys.path.insert(0, PROJECT)
fresh_data("lilchat-attach")
import attachments  # noqa: E402
import store  # noqa: E402

root = tempfile.mkdtemp(prefix="lilchat-attach-")


def write(name, text, folder=root):
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


try:
    md = write("notes.md", "# Title\n\nThe CPI rose 2.9 percent.\n")
    csv = write("data.csv", "a,b\n1,2\n")
    pdf = write("paper.pdf", "%PDF-1.4 not really")
    binary = write("blob.bin", "x" * 50)
    hidden = write(".secret.txt", "shh")
    big = write("big.txt", "x" * (attachments.MAX_FILE_BYTES + 10))
    noext = write("README", "hello")

    check("markdown is accepted", attachments.skip_reason(md) is None)
    check("csv is accepted", attachments.skip_reason(csv) is None)
    check("a file without an extension is refused",
          attachments.skip_reason(noext) is not None, str(attachments.skip_reason(noext)))
    check("a .pdf is allowed through to the extractor", attachments.skip_reason(pdf) is None)
    item, why = attachments.read_item(pdf)
    check("a broken PDF comes back with a plain reason",
          item is None and "not a readable PDF" in (why or ""), str(why))
    check("a binary extension is refused with a reason",
          "not supported" in (attachments.skip_reason(binary) or ""), str(attachments.skip_reason(binary)))
    tiny = [write("a.docx", "PK"), write("b.png", "x"), write("c.doc", "x")]
    check("a .docx, a picture and a .doc are allowed through",
          all(attachments.skip_reason(f) is None for f in tiny), str([attachments.skip_reason(f) for f in tiny]))
    check("hidden files are refused",
          attachments.skip_reason(hidden) == "hidden file", str(attachments.skip_reason(hidden)))
    check("a text file larger than 8 MB is refused",
          "larger than 8 MB" in (attachments.skip_reason(big) or ""), str(attachments.skip_reason(big)))

    got = attachments.gather([md, csv, pdf, big])
    check("gather keeps the text files", [f["name"] for f in got["files"]] == ["notes.md", "data.csv"],
          str([f["name"] for f in got["files"]]))
    check("gather explains every skip", len(got["skipped"]) == 2, str(got["skipped"]))
    check("tokens are characters / 4", got["files"][0]["tokens"] == max(1, round(got["files"][0]["chars"] / 4)),
          str(got["files"][0]))

    many = [write(f"f{i}.txt", "abc") for i in range(attachments.MAX_FILES + 5)]
    capped = attachments.gather(many)
    check(f"at most {attachments.MAX_FILES} files per message",
          len(capped["files"]) == attachments.MAX_FILES, str(len(capped["files"])))
    check("the extras are reported", len(capped["skipped"]) == 5, str(len(capped["skipped"])))

    # A long text file is cut at the limit with a note (like a long PDF) —
    # not refused — and the limit is the Settings → Chats setting.
    huge = write("huge.txt", "y" * (attachments.MAX_TOTAL_CHARS + 100))
    over = attachments.gather([huge])
    hf = (over["files"] or [{}])[0]
    check("a long text file is cut at the 30,000-character limit, not skipped",
          len(over["files"]) == 1 and len(hf.get("text") or "") <= attachments.MAX_TOTAL_CHARS + 200
          and (hf.get("text") or "").endswith("[stopped at the 30,000-character limit]")
          and (hf.get("meta") or {}).get("truncated") is True, str(over["skipped"])[:120])
    s = store.load_settings()
    s["maxDocChars"] = 100_000
    store.save_settings(s)
    try:
        wide = attachments.gather([huge])
        wf = (wide["files"] or [{}])[0]
        check("raising the setting lets the whole 30,100-character file through",
              len(wide["files"]) == 1 and len(wf.get("text") or "") == 30_100
              and "stopped at" not in (wf.get("text") or ""), str(len(wf.get("text") or "")))
        over2 = attachments.gather([huge, write("huge2.txt", "z" * 80_000)])
        check("the raised limit is still a per-message total (30,100 + 80,000 > 100,000)",
              len(over2["files"]) == 1 and over2["skipped"] and "100,000" in over2["skipped"][0]["reason"],
              str(over2["skipped"])[:160])
    finally:
        s = store.load_settings()
        s["maxDocChars"] = 30_000
        store.save_settings(s)

    # folders: three levels deep, skipping build and dependency folders
    tree = os.path.join(root, "project")
    write("one.md", "a", tree)
    write("sub/two.py", "b", tree)
    write("sub/deep/three.txt", "c", tree)
    write("sub/deep/deeper/four.md", "d", tree)          # level 4: not listed
    write("node_modules/pkg/index.js", "e", tree)
    write(".git/config", "f", tree)
    write("sub/pic.png", "g", tree)

    found = attachments.walk_folder(tree)
    names = [f["name"] for f in found["files"]]
    check("folder walk lists three levels", "one.md" in names and "sub/two.py" in names
          and os.path.join("sub", "deep", "three.txt") in names, str(names))
    check("folder walk stops at three levels", not any("deeper" in n for n in names), str(names))
    check("folder walk skips node_modules", not any("node_modules" in n for n in names), str(names))
    check("folder walk skips .git", not any(".git" in n for n in names), str(names))
    check("folder walk totals tokens", found["tokens"] > 0, str(found["tokens"]))
finally:
    import shutil
    shutil.rmtree(root, ignore_errors=True)

sys.exit(summary())
