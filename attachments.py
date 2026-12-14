# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading text files the user picked — nothing else.

lilchat has no file-read API. The only way text gets in is the native picker in
app.py, which hands back paths the user chose in the dialog; this module turns
those into chat attachments with hard limits, and reports what it skipped and
why. A file outside the user's selection is never opened.
"""
from __future__ import annotations

import os

MAX_FILE_BYTES = 200_000        # one file
MAX_FILES = 20                  # per message
MAX_TOTAL_CHARS = 30_000        # per message, all files together
MAX_FOLDER_DEPTH = 3            # folders are reviewed three levels deep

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

SKIP_DIRS = {
    "node_modules", ".git", ".svn", ".hg", "__pycache__", ".venv", "venv",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build", ".next", ".cache",
    "Library", "Applications", "System", ".Trash",
}

BINARY_EXTS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf", ".pages",
    ".numbers", ".key", ".odt", ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".tif", ".tiff", ".bmp",
    ".ico", ".icns", ".svgz", ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg",
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".dmg", ".pkg", ".exe", ".bin",
    ".so", ".dylib", ".o", ".a", ".class", ".jar", ".pyc", ".db", ".sqlite",
    ".woff", ".woff2", ".ttf", ".otf", ".sketch", ".fig", ".psd", ".ai",
}


def _ext(path: str) -> str:
    base = os.path.basename(path).lower()
    if base in ("dockerfile", "makefile", "readme"):
        return "." + base
    return os.path.splitext(base)[1]


def skip_reason(path: str) -> str | None:
    """Why this path cannot become an attachment, or None if it can."""
    name = os.path.basename(path)
    if name.startswith("."):
        return "hidden file"
    ext = _ext(path)
    if ext in BINARY_EXTS:
        return f"{ext} files are not text (no PDF or Office support yet)"
    if ext not in TEXT_EXTS:
        return "not a text file"
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return f"cannot read it ({e.strerror or e})"
    if size > MAX_FILE_BYTES:
        return f"larger than {MAX_FILE_BYTES // 1000} KB"
    if size == 0:
        return "empty file"
    return None


def read_item(path: str) -> tuple[dict | None, str | None]:
    """(item, None) or (None, reason). Never raises."""
    reason = skip_reason(path)
    if reason:
        return None, reason
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        return None, f"cannot read it ({e.strerror or e})"
    if len(raw) > MAX_FILE_BYTES:
        return None, f"larger than {MAX_FILE_BYTES // 1000} KB"
    text = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n")
    if "\x00" in text:
        return None, "looks binary"
    return {
        "name": os.path.basename(path),
        "path": path,
        "chars": len(text),
        "tokens": max(1, round(len(text) / 4)),
        "text": text,
    }, None


def gather(paths: list[str], max_files: int = MAX_FILES,
           max_chars: int = MAX_TOTAL_CHARS) -> dict:
    """Turn a picker selection into attachments plus a list of skips."""
    files: list[dict] = []
    skipped: list[dict] = []
    total = 0

    for path in paths or []:
        if len(files) >= max_files:
            skipped.append({"name": os.path.basename(path), "reason": f"only {max_files} files at a time"})
            continue
        item, reason = read_item(path)
        if reason or item is None:
            skipped.append({"name": os.path.basename(path), "reason": reason or "unreadable"})
            continue
        if total + item["chars"] > max_chars:
            skipped.append({"name": item["name"],
                            "reason": f"over the {max_chars:,} character limit for one message"})
            continue
        total += item["chars"]
        files.append(item)

    return {"files": files, "skipped": skipped,
            "chars": total, "tokens": max(1, round(total / 4)) if files else 0}


def walk_folder(root: str, max_depth: int = MAX_FOLDER_DEPTH) -> dict:
    """List the text files in a folder, three levels deep, for the review sheet."""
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
            item["name"] = rel
            files.append(item)
        if cut_off:
            break

    total = sum(f["chars"] for f in files)
    return {"root": root, "files": files, "skipped": skipped,
            "chars": total, "tokens": max(1, round(total / 4)) if files else 0,
            "cut_off": cut_off}
