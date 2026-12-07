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


# ── paths ────────────────────────────────────────────────────────────────
def data_dir() -> Path:
    """Data root. LILCHAT_DATA_DIR lets tests and development runs stay away
    from the real Application Support folder."""
    override = os.environ.get("LILCHAT_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / APP_NAME


def logs_dir() -> Path:
    override = os.environ.get("LILCHAT_LOG_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Logs" / APP_NAME


def chats_dir() -> Path:
    return data_dir() / "chats"


def settings_path() -> Path:
    return data_dir() / "settings.json"


def index_path() -> Path:
    return chats_dir() / "index.json"


def modes_path() -> Path:
    return data_dir() / "modes.json"


def searxng_log_path() -> Path:
    return logs_dir() / "searxng.log"


def ensure_layout() -> None:
    for p in (data_dir(), chats_dir(), logs_dir()):
        p.mkdir(parents=True, exist_ok=True)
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
def default_settings() -> dict:
    return {
        "version": 1,
        "llmBaseUrl": "http://localhost:8086",
        "searxngUrl": "http://localhost:8888",
        "autoStartSearxng": True,
        "lanAccess": True,
        # Provider + model + prompt move into modes in the next phase; for now
        # they stay here so the existing single-chat UI keeps working.
        "chat": {"provider": "lan", "model": "", "systemPrompt": ""},
        "apiKeys": {"claude": "", "openai": ""},
        "window": {"width": 1180, "height": 820, "x": None, "y": None},
        "ui": {"lastMode": None, "chatPanelCollapsed": False},
    }


def normalize_settings(raw) -> dict:
    s = default_settings()
    if not isinstance(raw, dict):
        return s
    for key in ("version", "llmBaseUrl", "searxngUrl", "autoStartSearxng", "lanAccess"):
        if key in raw:
            s[key] = raw[key]
    for group in ("chat", "apiKeys", "window", "ui"):
        if isinstance(raw.get(group), dict):
            s[group].update({k: v for k, v in raw[group].items() if k in s[group]})
    # types that the UI trusts
    s["lanAccess"] = bool(s["lanAccess"])
    s["autoStartSearxng"] = bool(s["autoStartSearxng"])
    if s["chat"].get("provider") not in ("lan", "claude", "openai"):
        s["chat"]["provider"] = "lan"
    for k in ("model", "systemPrompt"):
        if not isinstance(s["chat"].get(k), str):
            s["chat"][k] = ""
    for k in ("claude", "openai"):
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


def chat_index() -> list[dict]:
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


def put_chat(chat: dict) -> dict:
    cid = str(chat.get("id") or "")
    if not valid_id(cid):
        raise ValueError("invalid chat id")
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
        write_json(chats_dir() / f"{cid}.json", chat, private=True)
        idx = [e for e in chat_index() if e.get("id") != cid]
        idx.append(_entry(chat))
        write_json(index_path(), idx)
    return _entry(chat)


def delete_chat(chat_id: str) -> bool:
    if not valid_id(chat_id):
        return False
    with _lock:
        path = chats_dir() / f"{chat_id}.json"
        existed = path.exists()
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
