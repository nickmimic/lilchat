# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plain-JSON storage for lilchat.

Everything lives under ~/Library/Application Support/lilchat/:

    settings.json          user config + API keys (mode 0600)
    chats/index.json       [{id, title, updatedAt, modeId?, sourceId?}]
    chats/<chatId>.json    one file per conversation

Writes are atomic: the new JSON is written to a temp file in the same
directory, fsynced, then renamed over the old one. A crash mid-write can
therefore never truncate an existing chat.

No third-party dependencies; Python stdlib only, like the rest of lilchat.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_NAME = "lilchat"

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")

# One lock for the whole store: lilchat writes a handful of small files, so
# contention is irrelevant and this keeps the index from being rewritten by
# two request threads at once.
_lock = threading.RLock()

_settings_cache: tuple[tuple[int, int] | None, dict | None] = (None, None)
# mode id -> set of folder ids, cached by modes.json's mtime so a chat write
# does not re-parse the whole file.
_folders_cache: tuple[tuple[int, int], dict] | None = None


# ── paths ────────────────────────────────────────────────────────────────
REAL_DATA_DIR = Path.home() / "Library" / "Application Support" / APP_NAME


def data_dir() -> Path:
    """Data root. LILCHAT_DATA_DIR lets tests and development runs stay away
    from the real Application Support folder.

    Under LILCHAT_TEST the real folder is refused outright: a suite that
    forgets to set a temp dir fails loudly instead of editing your chats.
    """
    override = os.environ.get("LILCHAT_DATA_DIR")
    root = Path(override).expanduser() if override else REAL_DATA_DIR
    if os.environ.get("LILCHAT_TEST") == "1":
        try:
            if root.resolve() == REAL_DATA_DIR.resolve():
                raise RuntimeError(
                    "refusing to run tests against the real data dir "
                    f"({root}); set LILCHAT_DATA_DIR to a temporary folder")
        except OSError:
            pass
    return root


def logs_dir() -> Path:
    override = os.environ.get("LILCHAT_LOG_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Logs" / APP_NAME


def chats_dir() -> Path:
    return data_dir() / "chats"


def trash_dir() -> Path:
    """Deleted chats, modes and folders wait here until restored or purged."""
    return data_dir() / "trash"


def settings_path() -> Path:
    return data_dir() / "settings.json"


def index_path() -> Path:
    return chats_dir() / "index.json"


def modes_path() -> Path:
    return data_dir() / "modes.json"


def searxng_log_path() -> Path:
    return logs_dir() / "searxng.log"


def ensure_layout() -> None:
    for p in (data_dir(), chats_dir(), logs_dir(), trash_dir()):
        p.mkdir(parents=True, exist_ok=True)
        # Chats are private: keep other accounts on the Mac out of the tree.
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass
    # A pre-existing settings.json may have been created by another program
    # with default permissions; it holds API keys, so tighten it once.
    try:
        if settings_path().exists():
            os.chmod(settings_path(), 0o600)
    except OSError:
        pass


# ── JSON primitives ──────────────────────────────────────────────────────
def read_json(path: Path, default=None):
    """Read JSON, tolerating a corrupt file. A corrupt chat is moved aside
    (never deleted) so the user can recover it by hand."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        if path.exists():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            aside = path.with_name(f"{path.name}.corrupt-{stamp}")
            try:
                os.replace(path, aside)
                print(f"lilchat: {path} was unreadable ({e}); moved to {aside}", file=sys.stderr)
            except OSError:
                pass
        return default


def write_json(path: Path, obj, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if private:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── settings ─────────────────────────────────────────────────────────────
# Region drives SearXNG's language and the keyed providers' country/language.
SEARCH_REGIONS = ("auto", "en-US", "en-GB", "en-CA", "en-AU", "de-DE",
                  "fr-FR", "es-ES", "ja-JP")
SEARCH_PROVIDERS = ("none", "brave", "tavily", "serper")

# Document text limits (characters). 30,000 is the default; the setting can
# raise it to 2,000,000 for whole books — the ceiling is the model's context.
DEFAULT_DOC_CHARS = 30_000
MIN_DOC_CHARS = 5_000
MAX_DOC_CHARS = 2_000_000


def max_doc_chars() -> int:
    """The user's document-text limit, from Settings → Chats."""
    try:
        return int(load_settings().get("maxDocChars") or DEFAULT_DOC_CHARS)
    except (TypeError, ValueError):
        return DEFAULT_DOC_CHARS


def default_settings() -> dict:
    return {
        "version": 1,
        "llmBaseUrl": "http://localhost:8086",
        "searxngUrl": "http://localhost:8888",
        "autoStartSearxng": True,
        "lanAccess": True,
        "searchRegion": "en-US",
        "searchProvider": "none",
        # How much document text one message may carry (Settings → Chats).
        # Feeds extract's per-document limit, attachments' per-message total,
        # clean_message's save ceiling and the page's composer.
        "maxDocChars": DEFAULT_DOC_CHARS,
        # Provider + model + prompt move into modes in the next phase; for now
        # they stay here so the existing single-chat UI keeps working.
        "chat": {"provider": "lan", "model": "", "systemPrompt": ""},
        "apiKeys": {"claude": "", "openai": "", "search": ""},
        "window": {"width": 1180, "height": 820, "x": None, "y": None},
        "ui": {"lastMode": None, "lastChat": None, "chatPanelCollapsed": False,
               "gettingStartedSeeded": False, "guideShown": False},
    }


def normalize_settings(raw) -> dict:
    s = default_settings()
    if not isinstance(raw, dict):
        return s
    for key in ("version", "llmBaseUrl", "searxngUrl", "autoStartSearxng", "lanAccess",
                "searchRegion", "searchProvider"):
        if key in raw:
            s[key] = raw[key]
    for group in ("chat", "apiKeys", "window", "ui"):
        if isinstance(raw.get(group), dict):
            s[group].update({k: v for k, v in raw[group].items() if k in s[group]})
    # types that the UI trusts
    s["lanAccess"] = bool(s["lanAccess"])
    s["autoStartSearxng"] = bool(s["autoStartSearxng"])
    if s.get("searchRegion") not in SEARCH_REGIONS:
        s["searchRegion"] = "en-US"
    if s.get("searchProvider") not in SEARCH_PROVIDERS:
        s["searchProvider"] = "none"
    try:
        chars = int(raw.get("maxDocChars") or DEFAULT_DOC_CHARS)
    except (TypeError, ValueError):
        chars = DEFAULT_DOC_CHARS
    s["maxDocChars"] = max(MIN_DOC_CHARS, min(MAX_DOC_CHARS, chars))
    if s["chat"].get("provider") not in ("lan", "claude", "openai"):
        s["chat"]["provider"] = "lan"
    for k in ("model", "systemPrompt"):
        if not isinstance(s["chat"].get(k), str):
            s["chat"][k] = ""
    for k in ("claude", "openai", "search"):
        if not isinstance(s["apiKeys"].get(k), str):
            s["apiKeys"][k] = ""
    return s


def load_settings() -> dict:
    global _settings_cache
    with _lock:
        p = settings_path()
        try:
            st = p.stat()
        except FileNotFoundError:
            s = default_settings()
            write_json(p, s, private=True)
            _settings_cache = ((0, 0), s)  # type: ignore[assignment]
            return copy.deepcopy(s)

        key = (st.st_mtime_ns, st.st_size)
        if _settings_cache[0] == key and _settings_cache[1] is not None:
            return copy.deepcopy(_settings_cache[1])

        s = normalize_settings(read_json(p, {}))
        _settings_cache = (key, s)  # type: ignore[assignment]
        return copy.deepcopy(s)


def save_settings(settings: dict) -> dict:
    global _settings_cache
    s = normalize_settings(settings)
    with _lock:
        write_json(settings_path(), s, private=True)
        try:
            st = settings_path().stat()
            _settings_cache = ((st.st_mtime_ns, st.st_size), s)  # type: ignore[assignment]
        except OSError:
            pass
    return copy.deepcopy(s)


# ── chats ────────────────────────────────────────────────────────────────
def valid_id(chat_id: str) -> bool:
    return bool(_ID_RE.match(chat_id or ""))


def _entry(chat: dict) -> dict:
    e = {
        "id": chat["id"],
        "title": chat.get("title") or "Untitled",
        "updatedAt": int(chat.get("updatedAt") or chat.get("createdAt")
                         or chat.get("created") or 0),
    }
    if chat.get("modeId"):
        e["modeId"] = chat["modeId"]
    if chat.get("sourceId"):
        e["sourceId"] = chat["sourceId"]
    if chat.get("folderId"):
        e["folderId"] = chat["folderId"]
    return e


def _rebuild_index() -> list[dict]:
    """Only runs when index.json is missing (first launch after an upgrade,
    or someone deleted it). Reading every chat once is cheaper than asking the
    UI to load them all."""
    entries = []
    for path in chats_dir().glob("*.json"):
        if path.name == "index.json":
            continue
        chat = read_json(path, None)
        if isinstance(chat, dict) and chat.get("messages") is not None:
            chat.setdefault("id", path.stem)
            entries.append(_entry(chat))
    write_json(index_path(), entries)
    return entries


_seed_done = False


def ensure_seeded() -> None:
    """Make sure a fresh install has its guide chat before anyone lists chats.

    The page asks for /api/modes and /api/chats in parallel; seeding lived in
    load_modes(), so the chat list could be answered first and the Getting
    Started chat was missing on the very first paint.
    """
    global _seed_done
    if _seed_done:
        return
    _seed_done = True
    try:
        load_modes()
    except Exception as e:                      # never break a list over this
        print(f"lilchat: could not seed the guide chat: {e}", flush=True)


def chat_index() -> list[dict]:
    ensure_seeded()
    with _lock:
        idx = read_json(index_path(), None)
        if not isinstance(idx, list):
            return _rebuild_index()
        return idx


def get_chat(chat_id: str):
    if not valid_id(chat_id):
        return None
    chat = read_json(chats_dir() / f"{chat_id}.json", None)
    if not isinstance(chat, dict):
        return None
    chat.setdefault("id", chat_id)
    return chat


def _known_folders() -> dict:
    """{modeId: {folderId, …}} straight from modes.json, cached by mtime."""
    global _folders_cache
    p = modes_path()
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    if _folders_cache is not None and _folders_cache[0] == key:
        return _folders_cache[1]
    data = read_json(p, {}) or {}
    raw = data.get("modes") if isinstance(data, dict) else data
    out: dict = {}
    for m in raw or []:
        if not isinstance(m, dict):
            continue
        out[str(m.get("id"))] = {str(f.get("id")) for f in (m.get("folders") or [])
                                 if isinstance(f, dict)}
    _folders_cache = (key, out)
    return out


# Attachment text lives in the chat file so a later turn can send it again.
# MAX_ATTACH_CHARS is the default limit (the setting can raise it);
# HARD_ATTACH_CHARS is the store's own ceiling, so a hand-edited or imported
# file cannot grow a chat without bound.
MAX_ATTACH_CHARS = DEFAULT_DOC_CHARS
HARD_ATTACH_CHARS = MAX_DOC_CHARS
MAX_IMAGE_CHARS = 6_000_000      # one picture as a data URL (extract.py's cap)
IMAGE_PREFIXES = ("data:image/jpeg;base64,", "data:image/png;base64,",
                  "data:image/webp;base64,", "data:image/gif;base64,")
KINDS = ("pdf", "docx", "doc")


def _clean_meta(raw) -> dict:
    """The extraction facts a chip shows: pages, tables, pictures left out."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in ("pages", "tables", "images"):
        try:
            n = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            out[key] = min(n, 100_000)
    if raw.get("ocr") is True:
        out["ocr"] = True
    if raw.get("truncated") is True:
        out["truncated"] = True
    if raw.get("plain") is True:
        out["plain"] = True
    pages = raw.get("imagePages")
    if isinstance(pages, list):
        nums = [int(p) for p in pages[:40] if isinstance(p, (int, float)) and int(p) > 0]
        if nums:
            out["imagePages"] = nums
    return out


def clean_message(msg):
    """Bound and type-check one message's attached files and pictures."""
    if not isinstance(msg, dict):
        return msg
    files = msg.get("files")
    if not isinstance(files, list):
        return msg
    clean = []
    for item in files:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:200]
        if not name:
            continue
        # A picture: a data:image URL and nothing else. Anything else (an
        # html data URL, a remote URL, a path) is not an image attachment.
        image = item.get("image")
        if image is not None:
            if not (isinstance(image, str) and image.startswith(IMAGE_PREFIXES)
                    and len(image) <= MAX_IMAGE_CHARS):
                continue
            try:
                width = max(0, min(20_000, int(item.get("width") or 0)))
                height = max(0, min(20_000, int(item.get("height") or 0)))
                tokens = max(1, min(1_000_000, int(item.get("tokens") or 1000)))
            except (TypeError, ValueError):
                width = height = 0
                tokens = 1000
            entry = {"name": name, "image": image, "mime": image[5:image.index(";")],
                     "width": width, "height": height, "chars": 0, "tokens": tokens}
            if item.get("removed") is True:
                entry["removed"] = True
            # A picture that came out of a PDF page or a Word file: the name
            # of that attachment, so its chip knows the pictures went along.
            if isinstance(item.get("fromDoc"), str) and item["fromDoc"].strip():
                entry["fromDoc"] = item["fromDoc"].strip()[:200]
            clean.append(entry)
            continue
        body = item.get("text")
        if not isinstance(body, str):
            continue
        body = body[:HARD_ATTACH_CHARS]
        entry = {"name": name, "text": body,
                 "chars": len(body), "tokens": max(1, round(len(body) / 4))}
        if item.get("removed") is True:
            entry["removed"] = True
        if item.get("lineNumbers") is True:
            entry["lineNumbers"] = True
        if item.get("kind") in KINDS:
            entry["kind"] = item["kind"]
        meta = _clean_meta(item.get("meta"))
        if meta:
            entry["meta"] = meta
        clean.append(entry)
    if clean:
        msg["files"] = clean
    else:
        msg.pop("files", None)
    return msg


def put_chat(chat: dict) -> dict:
    cid = str(chat.get("id") or "")
    if not valid_id(cid):
        raise ValueError("invalid chat id")
    if isinstance(chat.get("messages"), list):
        chat["messages"] = [clean_message(m) for m in chat["messages"]]
    with _lock:
        now = int(time.time() * 1000)
        chat["id"] = cid
        try:
            # older exports used `created`; keep the original date either way
            created = int(chat.get("createdAt") or chat.get("created") or now)
        except (TypeError, ValueError):
            created = now
        chat["createdAt"] = created
        chat["created"] = created
        chat["updatedAt"] = now
        if not chat.get("title"):
            chat["title"] = "Untitled"
        # A folder belongs to a mode; keep it only when that mode really has
        # it, otherwise the chat shows up in the main list as if unfiled.
        fid = chat.get("folderId")
        mode_id = str(chat.get("modeId") or "")
        if (isinstance(fid, str) and _ID_RE.match(fid)
                and fid in _known_folders().get(mode_id, set())):
            chat["folderId"] = fid
        else:
            chat.pop("folderId", None)
        write_json(chats_dir() / f"{cid}.json", chat, private=True)
        idx = [e for e in chat_index() if e.get("id") != cid]
        idx.append(_entry(chat))
        write_json(index_path(), idx)
    return _entry(chat)


def delete_chat(chat_id: str, parent_tid: str | None = None) -> bool:
    """Move a chat to the Trash. It stays restorable from Settings until the
    Trash is emptied; only that (or "Delete forever") really removes it."""
    if not valid_id(chat_id):
        return False
    with _lock:
        path = chats_dir() / f"{chat_id}.json"
        chat = read_json(path, None)
        existed = path.exists()
        if isinstance(chat, dict):
            chat.setdefault("id", chat_id)
            _trash_chat(chat, parent_tid)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        idx = [e for e in chat_index() if e.get("id") != chat_id]
        write_json(index_path(), idx)
        return existed


def all_chats() -> dict:
    """Full chat bodies, keyed by id, for export."""
    out = {}
    for entry in chat_index():
        chat = get_chat(entry.get("id", ""))
        if chat:
            out[chat["id"]] = chat
    return out


# ── Trash ────────────────────────────────────────────────────────────────
# Nothing a user deletes disappears at once. Chats, modes and folders are
# moved to <data>/trash (payload + one entry in trash/index.json) and listed
# in Settings → Trash, where each can be restored or deleted for good.
TRASH_KINDS = ("chat", "mode", "folder")


def _trash_index_path() -> Path:
    return trash_dir() / "index.json"


_TRASH_SUBDIR = {"chat": "chats", "mode": "modes", "folder": "folders"}


def _trash_payload_path(kind: str, tid: str) -> Path:
    return trash_dir() / _TRASH_SUBDIR.get(kind, kind) / f"{tid}.json"


def _trash_index() -> list:
    idx = read_json(_trash_index_path(), [])
    if not isinstance(idx, list):
        return []
    return [e for e in idx
            if isinstance(e, dict) and e.get("kind") in TRASH_KINDS
            and valid_id(str(e.get("tid") or ""))]


def _mode_label(mode_id) -> str:
    """A mode's display name straight from modes.json (no side effects)."""
    mode_id = str(mode_id or "")
    data = read_json(modes_path(), {}) or {}
    raw = data.get("modes") if isinstance(data, dict) else data
    for m in raw or []:
        if isinstance(m, dict) and m.get("id") == mode_id:
            return str(m.get("name") or mode_id)
    return mode_id


def _free_tid(wanted: str) -> str:
    """A trash id: the item's own id when free, else stamped to stay unique."""
    wanted = str(wanted)
    taken = {e.get("tid") for e in _trash_index()}
    if wanted not in taken and valid_id(wanted):
        return wanted
    base = wanted[:50]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = f"{base}-{stamp}"
    n = 2
    while candidate in taken:
        candidate = f"{base[:40]}-{stamp}-{n}"
        n += 1
    return candidate


def _trash_add(kind: str, tid: str, payload, entry: dict) -> None:
    """Write a payload and put its entry at the top of the index.
    Callers hold _lock."""
    write_json(_trash_payload_path(kind, tid), payload, private=True)
    idx = [e for e in _trash_index() if e.get("tid") != tid]
    idx.insert(0, entry)
    write_json(_trash_index_path(), idx, private=True)


def _trash_chat(chat: dict, parent_tid: str | None = None) -> str:
    """Keep a copy of a chat in the Trash and return its trash id."""
    cid = str(chat.get("id") or "")
    tid = _free_tid(cid)
    mode_id = str(chat.get("modeId") or "")
    entry = {
        "tid": tid, "kind": "chat", "id": cid,
        "title": str(chat.get("title") or "Untitled")[:200],
        "deletedAt": int(time.time() * 1000),
        "modeId": mode_id, "modeName": _mode_label(mode_id),
        "messages": len(chat.get("messages") or []),
    }
    if parent_tid:
        entry["parentTid"] = parent_tid
    _trash_add("chat", tid, chat, entry)
    return tid


def trash_list() -> list[dict]:
    """What is in the Trash, newest first, without the payloads."""
    with _lock:
        out = []
        for e in _trash_index():
            item = dict(e)
            try:
                item["size"] = _trash_payload_path(e["kind"], e["tid"]).stat().st_size
            except OSError:
                item["size"] = 0
            out.append(item)
        out.sort(key=lambda x: int(x.get("deletedAt") or 0), reverse=True)
        return out


def restore_trash(tid: str) -> dict:
    """Put a trashed item back. A mode brings back the chats that were
    deleted with it. Raises ValueError with a sentence a person can read."""
    if not valid_id(tid or ""):
        raise ValueError("Unknown Trash item.")
    with _lock:
        idx = _trash_index()
        entry = next((e for e in idx if e.get("tid") == tid), None)
        if entry is None:
            raise ValueError("That item is no longer in the Trash.")
        kind = entry["kind"]
        payload = read_json(_trash_payload_path(kind, tid), None)
        if payload is None:
            raise ValueError("The saved copy is missing or unreadable.")
        report = {"ok": True, "kind": kind, "id": entry.get("id"),
                  "title": entry.get("title"), "chats": 0, "modes": 0, "folders": 0}
        consumed = [(kind, tid)]

        if kind == "chat":
            if not isinstance(payload, dict) or not valid_id(str(payload.get("id") or "")):
                raise ValueError("The saved chat is not readable.")
            cid = payload["id"]
            if (chats_dir() / f"{cid}.json").exists():
                raise ValueError("A chat with this id already exists; delete it first.")
            modes = load_modes()
            ids = [m["id"] for m in modes]
            if payload.get("modeId") not in ids:
                # Its mode is gone as well: file it under the first mode so it
                # can be seen again, instead of hiding in a missing mode.
                payload["modeId"] = ids[0]
                payload.pop("folderId", None)
            elif (payload.get("folderId")
                  and payload["folderId"] not in _known_folders().get(payload["modeId"], set())):
                payload.pop("folderId", None)
            write_json(chats_dir() / f"{cid}.json", payload, private=True)
            cur = [e for e in chat_index() if e.get("id") != cid]
            cur.append(_entry(payload))
            write_json(index_path(), cur)
            report["id"] = cid
            report["modeId"] = payload.get("modeId")
            report["chats"] = 1

        elif kind == "mode":
            if not isinstance(payload, dict) or not valid_id(str(payload.get("id") or "")):
                raise ValueError("The saved mode is not readable.")
            modes = load_modes()
            if any(m["id"] == payload["id"] for m in modes):
                raise ValueError("A mode with this id already exists; delete it first.")
            try:
                clean = normalize_mode(payload, len(modes))
            except ValueError:
                raise ValueError("The saved mode is not readable.")
            write_json(modes_path(), {"version": MODES_VERSION, "modes": modes + [clean]})
            # The chats that were deleted together with the mode come back too.
            cur = chat_index()
            restored = 0
            for e in idx:
                if e.get("kind") != "chat" or e.get("parentTid") != tid:
                    continue
                chat = read_json(_trash_payload_path("chat", e["tid"]), None)
                cid = str((chat or {}).get("id") or "")
                if not isinstance(chat, dict) or not valid_id(cid):
                    continue
                if (chats_dir() / f"{cid}.json").exists():
                    continue
                chat["modeId"] = clean["id"]
                chat.pop("folderId", None)
                write_json(chats_dir() / f"{cid}.json", chat, private=True)
                cur.append(_entry(chat))
                consumed.append(("chat", e["tid"]))
                restored += 1
            if restored:
                write_json(index_path(), cur)
            report["modes"] = 1
            report["chats"] = restored
            report["folders"] = len(clean.get("folders") or [])

        elif kind == "folder":
            folder = payload.get("folder") if isinstance(payload, dict) else None
            mode_id = str((payload or {}).get("modeId") or entry.get("modeId") or "")
            if not isinstance(folder, dict) or not valid_id(str(folder.get("id") or "")):
                raise ValueError("The saved folder is not readable.")
            modes = load_modes()
            mode = next((m for m in modes if m["id"] == mode_id), None)
            if mode is None:
                raise ValueError("The mode this folder belonged to is gone; restore that mode first.")
            if any(f["id"] == folder["id"] for f in mode.get("folders") or []):
                raise ValueError("That folder already exists in the mode.")
            before = len(mode.get("folders") or [])
            folders = normalize_folders((mode.get("folders") or []) + [folder])
            if len(folders) <= before:
                raise ValueError(f"A mode can hold at most {MAX_FOLDERS} folders; remove one first.")
            mode["folders"] = folders
            write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})
            report["folders"] = 1
            report["modeId"] = mode_id

        gone = {t for _, t in consumed}
        write_json(_trash_index_path(), [e for e in idx if e.get("tid") not in gone], private=True)
        for k, t in consumed:
            try:
                _trash_payload_path(k, t).unlink()
            except FileNotFoundError:
                pass
        return report


def purge_trash(tid: str) -> int:
    """Permanently delete one trashed item (with the chats that went with a
    mode). Returns how many items were removed. This cannot be undone."""
    if not valid_id(tid or ""):
        raise ValueError("Unknown Trash item.")
    with _lock:
        idx = _trash_index()
        entry = next((e for e in idx if e.get("tid") == tid), None)
        if entry is None:
            raise ValueError("That item is no longer in the Trash.")
        targets = [entry]
        if entry["kind"] == "mode":
            targets += [e for e in idx
                        if e.get("kind") == "chat" and e.get("parentTid") == tid]
        for e in targets:
            try:
                _trash_payload_path(e["kind"], e["tid"]).unlink()
            except FileNotFoundError:
                pass
        gone = {e["tid"] for e in targets}
        write_json(_trash_index_path(), [e for e in idx if e.get("tid") not in gone], private=True)
        return len(targets)


def empty_trash() -> int:
    """Permanently delete everything in the Trash; returns the item count."""
    with _lock:
        idx = _trash_index()
        for e in idx:
            try:
                _trash_payload_path(e["kind"], e["tid"]).unlink()
            except FileNotFoundError:
                pass
        write_json(_trash_index_path(), [], private=True)
        return len(idx)


# ── Migrating a long chat ────────────────────────────────────────────────
MAX_SUMMARY_CHARS = 60_000


def _new_chat_id() -> str:
    while True:
        cid = "c" + os.urandom(5).hex()
        if not (chats_dir() / f"{cid}.json").exists():
            return cid


def _folder_name(mode: dict, base: str) -> str:
    """`base`, or `base 2`, `base 3`… when the mode already has that name."""
    names = {str(f.get("name") or "").strip().lower() for f in mode.get("folders") or []}
    base = (base or "Chat").strip()[:56] or "Chat"
    if base.lower() not in names:
        return base
    for n in range(2, 1000):
        suffix = f" {n}"
        cand = base[:60 - len(suffix)] + suffix
        if cand.lower() not in names:
            return cand
    return base[:50] + " " + os.urandom(2).hex()


def migrate_chat(chat_id: str, summary: str) -> dict:
    """Continue a long chat in a fresh one.

    The old chat is filed in a folder — its own when it is not in one yet (a
    new folder named after the chat, or '<title> 2' if that name is taken) —
    and 'RE: <title>' is created in the same folder holding the summary the
    model wrote plus every attachment the old chat carried (text and
    pictures), minus the ones taken out with the chip's ✕.
    """
    if not valid_id(chat_id or ""):
        raise ValueError("Unknown chat.")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("The summary is empty.")
    summary = summary.strip()[:MAX_SUMMARY_CHARS]

    with _lock:
        chat = read_json(chats_dir() / f"{chat_id}.json", None)
        if not isinstance(chat, dict):
            raise ValueError("That chat no longer exists.")
        modes = load_modes()
        mode_id = str(chat.get("modeId") or "")
        mode = next((m for m in modes if m["id"] == mode_id), None)
        if mode is None:
            raise ValueError("The chat's mode is gone; restore it first.")
        title = str(chat.get("title") or "Untitled").strip()[:200] or "Untitled"

        folders = list(mode.get("folders") or [])
        folder = next((f for f in folders if f.get("id") == chat.get("folderId")), None)
        made_folder = False
        if folder is None:
            if len(folders) >= MAX_FOLDERS:
                raise ValueError(f"A mode can hold at most {MAX_FOLDERS} folders; "
                                 "file this chat in one or delete a folder first.")
            fid = "f" + os.urandom(4).hex()
            while any(f.get("id") == fid for f in folders):
                fid = "f" + os.urandom(4).hex()
            folder = {"id": fid, "name": _folder_name(mode, title), "open": True, "order": []}
            folders.append(folder)
            mode["folders"] = folders
            made_folder = True

        files = []
        for m in chat.get("messages") or []:
            if not isinstance(m, dict) or m.get("local"):
                continue
            for f in m.get("files") or []:
                if isinstance(f, dict) and not f.get("removed") and (f.get("text") or f.get("image")):
                    files.append(copy.deepcopy(f))

        now = int(time.time() * 1000)
        new_id = _new_chat_id()
        new_title = ("RE: " + title)[:200]
        intro = {"role": "user", "summaryOf": chat_id,
                 "content": f"Summary of the previous chat “{title}” (continued here):\n\n{summary}"}
        if files:
            intro["files"] = files
        intro = clean_message(intro)
        new_chat = {"id": new_id, "modeId": mode_id, "title": new_title,
                    "folderId": folder["id"], "createdAt": now, "updatedAt": now,
                    "messages": [intro]}

        order = [c for c in (folder.get("order") or []) if c not in (chat_id, new_id)]
        folder["order"] = (order + [chat_id, new_id])[-MAX_ORDER:]
        write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})

        chat["folderId"] = folder["id"]
        write_json(chats_dir() / f"{chat_id}.json", chat, private=True)
        write_json(chats_dir() / f"{new_id}.json", new_chat, private=True)

        idx = []
        for e in chat_index():
            if e.get("id") == chat_id:
                e = dict(e, folderId=folder["id"])
            if e.get("id") != new_id:
                idx.append(e)
        idx.append(_entry(new_chat))
        write_json(index_path(), idx)
        return {"ok": True, "chatId": new_id, "title": new_title,
                "folderId": folder["id"], "folderName": folder["name"],
                "madeFolder": made_folder, "files": len(files)}


# ── modes ────────────────────────────────────────────────────────────────
MODE_PROVIDERS = ("lan", "claude", "openai")
MAX_MODES = 40
MAX_FOLDERS = 30
MAX_ORDER = 500          # chat ids remembered per folder
MAX_PROMPT = 200_000

# ── Getting Started ──────────────────────────────────────────────────────
# Seeded once, deletable, restorable from Settings. Every message is
# `local: true`: it is displayed but never sent to a model.
GETTING_STARTED_ID = "start"
GETTING_STARTED_CHAT = "start-chat"
# Bump when the guide's text changes; stored copies older than this are
# refreshed on launch as long as nobody has talked to them.
GUIDE_VERSION = 6
_guide_checked = False

GETTING_STARTED_MESSAGES = (
    ("assistant",
     "Welcome to lilchat. This chat is a guide, not a model conversation — nothing here is "
     "sent anywhere. Delete this mode when you are done; Settings can bring it back."),
    ("user", "What are modes?"),
    ("assistant",
     "A mode is a saved setup: which model answers, how long the answer may be, whether it "
     "searches the web, and what instructions it gets. The mode sidebar lists them."),
    ("user", "What are the two sidebars?"),
    ("assistant",
     "The mode sidebar on the left lists modes. Beside it, the chat sidebar lists "
     "the chats of the selected mode. Click a mode to open its most recent chat, click "
     "it again to fold the chat sidebar away, drag it to reorder."),
    ("user", "Which modes came with the app?"),
    ("assistant",
     "Casual (plain chat), Search (web search on, 512 max tokens, short answers) and this "
     "guide. All of them can be edited or deleted."),
    ("user", "How do I make my own?"),
    ("assistant",
     "**+ Add** in the mode sidebar. Give it a name, an emoji and a model. Later, **Edit** "
     "next to the mode's name opens the same screen. Folders inside a mode group related "
     "chats."),
    ("user", "System prompt or skill file?"),
    ("assistant",
     "The system prompt is a sentence or two of standing instruction — “keep answers brief”, "
     "“answer in British English”. A skill file is a longer document (markdown or text) you "
     "attach in the editor; its text is copied into the mode and sent with every message."),
    ("user", "What's the token counter for?"),
    ("assistant",
     "Everything you attach is sent with every message, so a 9,000-token skill slows a local "
     "model and eats its context. The editor shows the estimated size (characters ÷ 4) and "
     "warns past about 2,000 tokens. Small is faster."),
    ("user", "Where do model settings live?"),
    ("assistant",
     "Per mode: provider, model, max tokens, thinking. Max tokens caps the reply — 512 for "
     "quick answers, more for long ones. Thinking is the local model's reasoning switch; "
     "Claude has no equivalent, so the toggle hides there."),
    ("user", "How does search work?"),
    ("assistant",
     "Turn it on in a mode and every message searches first. The note above the answer shows "
     "the cleaned query and each result's domain, official sources first. Any message that "
     "contains a link gets that page fetched and read, in every mode."),
    ("user", "And the keys?"),
    ("assistant",
     "Settings at the bottom of the mode sidebar holds the LLM server URL (default "
     "http://localhost:8086), the Claude and OpenAI keys, the search region and an optional "
     "search API key. Model names come from the provider — pick one or type it."),
    ("user", "Can I move chats in or out?"),
    ("assistant",
     "Settings → Chats: **Export all chats** writes one JSON file, **Import** reads a lilchat "
     "export or a Claude.ai conversations.json and files everything into the mode you pick. "
     "Folders travel with exports."),
    ("user", "What about my other devices?"),
    ("assistant",
     "Settings → Network. With “Allow other devices on my network” on, open "
     "“http://<your-mac>:8889/” from a phone or another Mac. The keys stay on this Mac: another "
     "device can chat but cannot read or change them."),
    ("user", "Can I attach a PDF or a Word file?"),
    ("assistant",
     "Yes — the **+** button takes text, PDF, Word and pictures. PDFs keep their page markers, "
     "tables become Markdown tables, and a picture inside one is noted as left out. A scanned PDF "
     "(no text layer) is offered for OCR; over 10 pages it tells you how long it will take first. "
     "`.docx` keeps headings, lists and tables; old `.doc` comes in as plain text. Pictures, and "
     "the pictures inside a PDF or Word file, reach a vision model when “This model can see images” "
     "is ticked in the mode editor — they go along on their own, and the chip’s `img` button takes "
     "them back out."),
    ("user", "I deleted a chat by mistake."),
    ("assistant",
     "Nothing is gone yet. Deleting a chat, a mode or a folder only moves it to the Trash — "
     "**Settings → Trash** lists what was deleted, with **Restore** and **Delete forever**. "
     "Restoring a mode brings back the chats that were deleted with it. Deleting from the "
     "Trash is the one step that cannot be undone, so it asks first."),
    ("user", "How much of a long PDF can I attach?"),
    ("assistant",
     "30,000 characters per message by default — about ten pages — for PDF, Word and text files "
     "together; a longer document is cut at a page with a note on its chip. **Settings → Chats → "
     "Most document text per message** raises it, up to 2,000,000 characters. What arrives still "
     "has to fit the model: the text is resent with every later turn of the chat."),
    ("user", "What happens when a long chat fills the model's context?"),
    ("assistant",
     "Give the mode its **Context window** in the mode editor (the number you started the model "
     "with; lilchat fills it in when the server reports one). The line under the message box then "
     "reads “~12,000 tokens in context · 46% of 32,768”. From **85%** a **Migrate chat…** button "
     "appears: the model writes a one-page summary you can edit, the old chat is filed in a folder, "
     "and **RE: <title>** starts in the same folder with that summary and the old chat's attachments."),
)

# Closing callout: rendered as a tinted block with a large "SCROLL TO TOP"
# button under it, so the end of the tour is a real place, not a dead stop.
GUIDE_CLOSING = ("That's the tour. Pick a mode and start typing, or delete this one and use "
                 "Settings → Restore Getting Started if you want it back.")


def getting_started_mode(settings: dict) -> dict:
    """Same provider/model as the migrated Casual mode, so it can answer if
    someone types into it, but with no prompt or skills."""
    chat = settings.get("chat") or {}
    provider = chat.get("provider") if chat.get("provider") in MODE_PROVIDERS else "lan"
    return {
        "id": GETTING_STARTED_ID,
        "contextWindow": 0,
        "name": "Getting Started",
        "icon": "svg:compass",
        "order": 0,
        "provider": provider,
        "model": (chat.get("model") or "").strip(),
        "search": False,
        "thinking": False,
        "maxTokens": 1024,
        "contextWarn": 6000,
        "systemPrompt": "",
        "skills": [],
        "readTop": False,
        "tellDate": False,
        "wordLimit": False,
        "vision": False,
        "folders": [],
    }


def getting_started_chat(mode_id: str = GETTING_STARTED_ID) -> dict:
    now = int(time.time() * 1000)
    messages = [{"role": role, "content": text, "local": True}
                for role, text in GETTING_STARTED_MESSAGES]
    messages.append({"role": "assistant", "content": GUIDE_CLOSING, "local": True,
                     "callout": True, "scrollTop": True})
    return {
        "id": GETTING_STARTED_CHAT,
        "modeId": mode_id,
        "title": "Getting Started",
        "createdAt": now,
        "updatedAt": now,
        "guideVersion": GUIDE_VERSION,
        "messages": messages,
    }


def default_modes(settings: dict) -> list[dict]:
    """First launch: carry the old global provider/model/prompt into Casual so
    an existing setup keeps working, and give Search the same model."""
    chat = settings.get("chat") or {}
    provider = chat.get("provider") if chat.get("provider") in MODE_PROVIDERS else "lan"
    model = (chat.get("model") or "").strip()
    prompt = chat.get("systemPrompt") or ""
    return [
        {
            "id": "casual", "name": "Casual", "icon": "svg:chat", "order": 0,
            "provider": provider, "model": model,
            "search": False, "thinking": False, "maxTokens": 1024,
            "systemPrompt": prompt, "skills": [], "readTop": False,
        },
        {
            "id": "search", "name": "Search", "icon": "svg:search", "order": 1,
            "provider": provider, "model": model,
            "search": True, "thinking": False, "maxTokens": 512,
            "systemPrompt": "", "skills": [], "readTop": True,
        },
    ]


def normalize_folders(raw) -> list[dict]:
    """Mode folders: [{id, name, open}]. Order is display order."""
    out, seen = [], set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:60]
        if not name:
            continue
        fid = str(item.get("id") or "").strip()
        if not _ID_RE.match(fid):
            fid = "f" + os.urandom(4).hex()
        if fid in seen:
            continue
        seen.add(fid)
        order = []
        for cid in item.get("order") or []:
            cid = str(cid)
            if _ID_RE.match(cid) and cid not in order:
                order.append(cid)
            if len(order) >= MAX_ORDER:
                break
        out.append({"id": fid, "name": name, "open": bool(item.get("open", True)),
                    "order": order})
        if len(out) >= MAX_FOLDERS:
            break
    return out


# The three built-in modes used emoji before the icon set existed. Their old
# glyph is upgraded in place; a mode the user made keeps whatever it has.
BUILTIN_ICONS = {
    ("casual", "💬"): "svg:chat",
    ("search", "🔎"): "svg:search",
    ("start", "🧭"): "svg:compass",
}

_ICON_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")


def normalize_icon(raw: str, mode_id: str) -> str:
    """Either "svg:<name>" from the built-in set, or a short emoji."""
    icon = (raw or "").strip()[:32]
    upgraded = BUILTIN_ICONS.get((mode_id, icon))
    if upgraded:
        return upgraded
    if icon.startswith("svg:"):
        name = icon[4:]
        return f"svg:{name}" if _ICON_NAME.match(name) else "svg:chat"
    return icon or "💬"


def normalize_mode(raw: dict, index: int = 0) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each mode must be an object")
    mid = str(raw.get("id") or "").strip()
    if mid and not _ID_RE.match(mid):
        raise ValueError(f"invalid mode id: {mid!r}")
    if not mid:
        mid = "m" + os.urandom(4).hex()

    try:
        max_tokens = int(raw.get("maxTokens") or 1024)
    except (TypeError, ValueError):
        max_tokens = 1024
    # The model's context window in tokens; 0 = not set (no meter, no
    # migrate button). Filled from the server when it reports one.
    try:
        context_window = int(raw.get("contextWindow") or 0)
    except (TypeError, ValueError):
        context_window = 0
    if context_window < 1024:
        context_window = 0
    context_window = min(10_000_000, context_window)

    skills = []
    for item in raw.get("skills") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:200]
        content = item.get("content")
        if name and isinstance(content, str):
            skills.append({"name": name, "content": content[:MAX_PROMPT]})

    return {
        "id": mid,
        "name": (str(raw.get("name") or "").strip()[:60] or f"Mode {index + 1}"),
        "icon": normalize_icon(str(raw.get("icon") or ""), mid),
        "order": index,
        "provider": raw.get("provider") if raw.get("provider") in MODE_PROVIDERS else "lan",
        "model": str(raw.get("model") or "").strip()[:200],
        "search": bool(raw.get("search")),
        "thinking": bool(raw.get("thinking")),
        "maxTokens": max(64, min(32768, max_tokens)),
        "systemPrompt": str(raw.get("systemPrompt") or "")[:MAX_PROMPT],
        "skills": skills,
        "folders": normalize_folders(raw.get("folders")),
        # One sentence appended to the system text telling the model its
        # length budget. On unless the user turns it off.
        "wordLimit": bool(raw.get("wordLimit", True)),
        # Warn in the composer once the conversation passes this many tokens.
        "contextWarn": max(500, min(200000, int(raw.get("contextWarn") or 6000))),
        # The model's context window (tokens), used for the fill percentage
        # and the Migrate chat button. 0 = unknown.
        "contextWindow": context_window,
        # Read the top search result's page (not just the snippet). On by
        # default only for the built-in Search mode, including for installs
        # that predate the option.
        "readTop": bool(raw.get("readTop", mid == "search")),
        # One line with today's date, for modes that do not search. On
        # unless the user turns it off.
        "tellDate": bool(raw.get("tellDate", True)),
        # Pictures (attached images, PDF pages) are sent as image parts only
        # when this is on. Defaults to what the model's name suggests.
        "vision": (bool(raw["vision"]) if isinstance(raw.get("vision"), bool)
                   else looks_like_vision_model(str(raw.get("model") or ""))),
    }


# Model names that are vision-language models. Only a default for the
# checkbox in the editor — the user can always turn it on or off.
_VISION_RE = re.compile(
    r"(?:^|[-_/.:])(?:vl|vision|llava|moondream|internvl|minicpm-v|glm-4v|kimi-vl|"
    r"llama-?3?\.?2?-?vision)(?:$|[-_/.:\d])|gemma-?3|pixtral|phi-4-multimodal|"
    r"granite.*vision|qwen.*vl|llama.*vision|mistral-small.*3\.[12]|"
    r"gpt-4o|gpt-4\.1|gpt-4-turbo|chatgpt-4o|claude", re.IGNORECASE)


def looks_like_vision_model(model: str) -> bool:
    return bool(model and _VISION_RE.search(str(model)))


# Version 2: the length-limit sentence and today's date are on by default
# (version 1 stored them off, and said so explicitly, so they are upgraded).
MODES_VERSION = 2


def _create_default_modes() -> list[dict]:
    modes = [normalize_mode(m, i) for i, m in enumerate(default_modes(load_settings()))]
    write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})
    return modes


def _upgrade_modes(raw: list, version: int) -> tuple[list, bool]:
    """One-time upgrade of stored modes. In version 1 the length-limit line and
    today's date were off unless ticked; both are on by default now."""
    if version >= MODES_VERSION:
        return raw, False
    out = []
    for item in raw or []:
        if isinstance(item, dict) and str(item.get("id") or "") != GETTING_STARTED_ID:
            item = {**item, "wordLimit": True, "tellDate": True}
        out.append(item)
    return out, True


def load_modes() -> list[dict]:
    """Modes, created on first use. Also adopts chats written before modes
    existed, so nothing disappears from the sidebar after upgrading."""
    with _lock:
        data = read_json(modes_path(), None)
        version = 1
        if isinstance(data, dict):
            raw = data.get("modes")
            try:
                version = int(data.get("version") or 1)
            except (TypeError, ValueError):
                version = 1
        elif isinstance(data, list):
            raw = data
        else:
            raw = None

        raw, upgraded = _upgrade_modes(raw or [], version)
        modes = []
        for i, item in enumerate(raw):
            try:
                modes.append(normalize_mode(item, i))
            except ValueError:
                continue            # skip a broken entry, keep the rest
        if not modes:
            modes = _create_default_modes()
        elif upgraded:
            # Keep the upgrade: a failed write only means it is redone next load.
            write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})

    _seed_getting_started(modes)
    ensure_guide_current()
    _assign_chat_modes(modes[0]["id"])
    return copy.deepcopy(modes)


def _seed_getting_started(modes: list[dict]) -> bool:
    """Add the guide mode once per install, including for people upgrading
    from a version that did not have it. Deleting it afterwards is final
    until Settings → Restore Getting Started."""
    s = load_settings()
    if s["ui"].get("gettingStartedSeeded"):
        return False

    s["ui"]["gettingStartedSeeded"] = True
    save_settings(s)

    if any(m["id"] == GETTING_STARTED_ID for m in modes):
        return False

    mode = getting_started_mode(s)
    mode["order"] = len(modes)
    modes.append(mode)
    with _lock:
        write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})
        put_chat(getting_started_chat(mode["id"]))
    return True


def _guide_is_untouched(chat) -> bool:
    """True when every message is one lilchat put there itself."""
    if not isinstance(chat, dict):
        return False
    messages = chat.get("messages") or []
    return bool(messages) and all(m.get("local") for m in messages)


def ensure_guide_current() -> bool:
    """Refresh an older, untouched guide once per launch.

    A guide chat someone has typed into keeps its messages forever; only a
    pure copy of the tour is replaced.
    """
    global _guide_checked
    if _guide_checked:
        return False
    _guide_checked = True

    chat = get_chat(GETTING_STARTED_CHAT)
    if not _guide_is_untouched(chat):
        return False
    try:
        version = int(chat.get("guideVersion") or 1)
    except (TypeError, ValueError):
        version = 1
    if version >= GUIDE_VERSION:
        return False

    fresh = getting_started_chat(chat.get("modeId") or GETTING_STARTED_ID)
    fresh["createdAt"] = chat.get("createdAt") or fresh["createdAt"]
    put_chat(fresh)
    return True


def restore_getting_started() -> dict:
    """Put the guide mode and its chat back, or refresh them."""
    global _guide_checked
    _guide_checked = True          # we handle the refresh here
    s = load_settings()
    refreshed = True
    with _lock:
        modes = load_modes()
        mode = next((m for m in modes if m["id"] == GETTING_STARTED_ID), None)
        if mode is None:
            mode = getting_started_mode(s)
            mode["order"] = len(modes)
            modes.append(mode)
            write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})

        existing = get_chat(GETTING_STARTED_CHAT)
        if existing and not _guide_is_untouched(existing):
            # Someone talked to this chat; a restore must not delete that.
            refreshed = False
        else:
            fresh = getting_started_chat(mode["id"])
            if existing and existing.get("createdAt"):
                fresh["createdAt"] = existing["createdAt"]
            put_chat(fresh)

    return {"modeId": GETTING_STARTED_ID, "chatId": GETTING_STARTED_CHAT,
            "refreshed": refreshed}


def save_modes(raw_modes: list) -> list[dict]:
    if not isinstance(raw_modes, list) or not raw_modes:
        raise ValueError("Keep at least one mode.")
    if len(raw_modes) > MAX_MODES:
        raise ValueError(f"Too many modes (max {MAX_MODES}).")

    clean, seen = [], set()
    for i, item in enumerate(raw_modes):
        mode = normalize_mode(item, i)
        if mode["id"] in seen:
            raise ValueError("Two modes share an id.")
        seen.add(mode["id"])
        clean.append(mode)

    with _lock:
        write_json(modes_path(), {"version": MODES_VERSION, "modes": clean})
    return copy.deepcopy(clean)


def delete_mode(mode_id: str, move_to: str | None = None) -> None:
    """Delete a mode. Its chats either move to `move_to`, or go to the Trash
    together with the mode; restoring the mode brings those chats back."""
    modes = load_modes()
    ids = [m["id"] for m in modes]
    if mode_id not in ids:
        raise ValueError("Unknown mode.")
    if len(modes) <= 1:
        raise ValueError("Keep at least one mode.")
    if move_to and (move_to == mode_id or move_to not in ids):
        raise ValueError("Pick a different mode to move chats to.")

    with _lock:
        mode = next(m for m in modes if m["id"] == mode_id)
        remaining = [m for m in modes if m["id"] != mode_id]
        for i, m in enumerate(remaining):
            m["order"] = i
        write_json(modes_path(), {"version": MODES_VERSION, "modes": remaining})

        tid = _free_tid(mode_id)
        kept, gone_with_it = [], 0
        for entry in chat_index():
            if entry.get("modeId") != mode_id:
                kept.append(entry)
                continue
            cid = entry.get("id", "")
            if move_to and valid_id(cid):
                chat = read_json(chats_dir() / f"{cid}.json", None)
                if isinstance(chat, dict):
                    chat["modeId"] = move_to
                    chat.pop("folderId", None)   # folders belong to a mode
                    write_json(chats_dir() / f"{cid}.json", chat, private=True)
                entry["modeId"] = move_to
                entry.pop("folderId", None)
                kept.append(entry)
            else:
                if valid_id(cid):
                    path = chats_dir() / f"{cid}.json"
                    chat = read_json(path, None)
                    if isinstance(chat, dict):
                        chat.setdefault("id", cid)
                        _trash_chat(chat, parent_tid=tid)
                        gone_with_it += 1
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
        write_json(index_path(), kept)

        # Last, so the mode sits on top of its chats in the Trash list.
        _trash_add("mode", tid, mode, {
            "tid": tid, "kind": "mode", "id": mode_id,
            "title": str(mode.get("name") or mode_id)[:200],
            "deletedAt": int(time.time() * 1000),
            "chats": gone_with_it,
            "folders": len(mode.get("folders") or []),
            "movedTo": _mode_label(move_to) if move_to else "",
        })


def delete_folder(mode_id: str, folder_id: str) -> None:
    """Drop a folder from a mode. Its chats go back to the plain list (no chat
    is ever deleted with a folder) and the folder itself goes to the Trash."""
    modes = load_modes()
    mode = next((m for m in modes if m["id"] == mode_id), None)
    if mode is None:
        raise ValueError("Unknown mode.")
    folder = next((f for f in mode["folders"] if f["id"] == folder_id), None)
    if folder is None:
        raise ValueError("Unknown folder.")

    with _lock:
        mode["folders"] = [f for f in mode["folders"] if f["id"] != folder_id]
        write_json(modes_path(), {"version": MODES_VERSION, "modes": modes})

        idx = chat_index()
        changed = False
        for entry in idx:
            if entry.get("modeId") != mode_id or entry.get("folderId") != folder_id:
                continue
            cid = entry.get("id", "")
            entry.pop("folderId", None)
            changed = True
            if not valid_id(cid):
                continue
            chat = read_json(chats_dir() / f"{cid}.json", None)
            if isinstance(chat, dict):
                chat.pop("folderId", None)
                write_json(chats_dir() / f"{cid}.json", chat, private=True)
        if changed:
            write_json(index_path(), idx)

        tid = _free_tid(folder_id)
        mode_name = str(mode.get("name") or mode_id)
        _trash_add("folder", tid,
                   {"modeId": mode_id, "modeName": mode_name, "folder": folder},
                   {"tid": tid, "kind": "folder", "id": folder_id,
                    "title": str(folder.get("name") or folder_id)[:200],
                    "deletedAt": int(time.time() * 1000),
                    "modeId": mode_id, "modeName": mode_name})


def _assign_chat_modes(default_id: str) -> None:
    """Chats without a mode (pre-modes data) belong to the first mode."""
    with _lock:
        idx = chat_index()
        changed = False
        for entry in idx:
            if entry.get("modeId"):
                continue
            cid = entry.get("id", "")
            if not valid_id(cid):
                continue
            chat = read_json(chats_dir() / f"{cid}.json", None)
            if not isinstance(chat, dict):
                continue
            chat["modeId"] = default_id
            write_json(chats_dir() / f"{cid}.json", chat, private=True)
            entry["modeId"] = default_id
            changed = True
        if changed:
            write_json(index_path(), idx)
