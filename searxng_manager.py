# SPDX-License-Identifier: AGPL-3.0-or-later
"""SearXNG on demand.

Nothing starts at launch: a chat-only session never pays for a search engine.
The first search (or opening a search-enabled mode) starts it, and it stops
itself after IDLE_SECONDS without a search. The idle timer is a single
threading.Timer, re-armed on each search — no polling loop anywhere.

A SearXNG already listening on the configured port is used as-is and never
stopped by us: that is the development override (run the system `searxng`
yourself and lilchat just talks to it).
"""
from __future__ import annotations

import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse

import store

# Stop after ten minutes with no search. LILCHAT_SEARXNG_IDLE shortens it for
# testing (e.g. LILCHAT_SEARXNG_IDLE=15).
IDLE_SECONDS = int(os.environ.get("LILCHAT_SEARXNG_IDLE", "600"))
START_WAIT = 12.0           # how long a first search may wait for the port

def app_resource_dir() -> str:
    """Where the bundled engine lives inside lilchat.app."""
    if not getattr(sys, "frozen", False):
        return ""
    # .../lilchat.app/Contents/MacOS/lilchat -> .../lilchat.app/Contents
    return os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "Resources")


def bundled_binary() -> str | None:
    """The frozen SearXNG shipped in the app, if this build has one."""
    candidates = []
    override = os.environ.get("LILCHAT_SEARXNG_BIN", "")
    if override:
        candidates.append(override)
    res = app_resource_dir()
    if res:
        candidates.append(os.path.join(res, "searxng", "searxng"))
    # A development tree: dist/searxng next to the sources.
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "dist", "searxng", "searxng"))
    for cand in candidates:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def bundled_info() -> dict | None:
    """Version and commit of the bundled engine, for Settings -> About."""
    binary = bundled_binary()
    if not binary:
        return None
    for base in (os.path.dirname(binary), os.path.join(app_resource_dir(), "searxng")):
        path = os.path.join(base, "searxng_build.json")
        if os.path.isfile(path):
            try:
                import json
                with open(path, encoding="utf-8") as fh:
                    info = json.load(fh)
                return {k: info.get(k) for k in ("version", "commit", "source")}
            except Exception:
                pass
    return {"version": "", "commit": "", "source": "https://github.com/searxng/searxng"}


SEARXNG_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/opt/local/bin",
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/bin"),
)

# Only engines tested to answer on a normal home connection. DuckDuckGo,
# Google, Yahoo and Google CSE carry most queries; bing is kept at a lower
# weight because it is easily skewed by the exit region; wikipedia is a
# reliable long tail. Everything else is left out on purpose — a full default
# engine set spends most of its time hitting CAPTCHAs and timeouts.
SEARXNG_ENGINES = (
    "duckduckgo", "google", "yahoo", "google cse", "bing", "wikipedia",
)

_lock = threading.Lock()
_proc = None
_log = None
_timer = None
_we_started = False
_last_error = ""


def search_path() -> str:
    parts = [p for p in SEARXNG_DIRS if os.path.isdir(p)]
    parts.append(os.environ.get("PATH", ""))
    return os.pathsep.join(p for p in parts if p)


def find_searxng() -> str | None:
    # The engine that ships with the app wins; a dev override can still point
    # at LILCHAT_SEARXNG_BIN, and a system searxng is used when there is no
    # bundled one (a development checkout of lilchat).
    bundled = bundled_binary()
    if bundled:
        return bundled

    for d in SEARXNG_DIRS:
        candidate = os.path.join(d, "searxng")
        if os.access(candidate, os.X_OK):
            return candidate

    found = shutil.which("searxng", path=search_path())
    if found:
        return found

    # Last resort: a login shell sees the user's real PATH.
    try:
        out = subprocess.run(["/bin/zsh", "-lc", "command -v searxng"],
                             capture_output=True, text=True, timeout=10).stdout
        path = out.strip().splitlines()[0] if out.strip() else ""
        if path and os.access(path, os.X_OK):
            return path
    except Exception:
        pass
    return None


def searxng_pins_settings(exe: str) -> bool:
    """A wrapper script that exports SEARXNG_SETTINGS_PATH wins over ours.

    Only a script is checked: a Mach-O binary contains that variable name as a
    string too, and reading it as text would make every binary look like a
    wrapper that pins its own settings.
    """
    try:
        with open(exe, "rb") as f:
            head = f.read(2048)
    except OSError:
        return False
    if b"\0" in head or not head.startswith((b"#!", b"# ")):
        return False
    return b"SEARXNG_SETTINGS_PATH" in head


def ensure_searxng_settings(url: str) -> str:
    """Write lilchat's own SearXNG config once, with a per-install secret."""
    conf_dir = store.data_dir() / "searxng"
    conf_dir.mkdir(parents=True, exist_ok=True)
    path = conf_dir / "settings.yml"
    secret_path = conf_dir / "secret_key"

    try:
        secret = secret_path.read_text(encoding="utf-8").strip()
    except OSError:
        secret = ""
    if len(secret) < 32:
        secret = secrets.token_hex(32)
        secret_path.write_text(secret, encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass

    try:
        port = urllib.parse.urlsplit(url if "//" in url else "//" + url).port or 8888
    except ValueError:
        port = 8888

    if path.exists():
        # Rewrite only when the port changed: a config pinned to the old port
        # would start SearXNG where nothing is listening for it.
        try:
            existing = path.read_text(encoding="utf-8")
        except OSError:
            existing = ""
        if f"  port: {port}\n" in existing:
            return str(path)

    lines = [
        "# Written by lilchat. Delete this file to have it rebuilt.",
        "use_default_settings:",
        "  engines:",
        "    keep_only:",
    ]
    lines += [f"      - {e}" for e in SEARXNG_ENGINES]
    lines.append("engines:")
    for e in SEARXNG_ENGINES:
        lines.append(f"  - name: {e}")
        lines.append("    disabled: false")
        if e == "bing":
            lines.append("    weight: 0.5")
    lines += [
        "server:",
        '  bind_address: "127.0.0.1"',
        f"  port: {port}",
        f'  secret_key: "{secret}"',
        "  limiter: false",
        'general:',
        '  contact_url: "https://github.com/nickmimic/lilchat"',
        '  donation_url: false',
        "search:",
        "  formats:",
        "    - html",
        "    - json",
        "outgoing:",
        "  request_timeout: 6.0",
        "  max_request_timeout: 10.0",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def _spawn(exe: str, url: str, conf: str | None):
    global _log
    env = dict(os.environ)
    env["PATH"] = search_path()
    # Its temp files (page caches, favicon downloads) belong with the rest of
    # the app's data, not in a world-readable /tmp.
    cache = store.data_dir() / "searxng" / "tmp"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = str(cache)
    except OSError:
        pass
    # A frozen engine has its data next to it; anything else is a system
    # install whose cwd should not matter.
    exe_dir = os.path.dirname(os.path.abspath(exe))
    workdir = exe_dir if os.path.isfile(os.path.join(exe_dir, "searxng_build.json")) \
        else os.path.expanduser("~")
    if conf:
        env["SEARXNG_SETTINGS_PATH"] = conf
    else:
        env.pop("SEARXNG_SETTINGS_PATH", None)
    if _log is None or _log.closed:
        _log = open(store.searxng_log_path(), "ab", buffering=0)
    try:
        return subprocess.Popen(
            [exe],
            stdin=subprocess.DEVNULL,
            stdout=_log,
            stderr=subprocess.STDOUT,
            cwd=workdir,
            env=env,
            start_new_session=True,   # own process group, so we can stop it cleanly
        )
    except OSError as e:
        print(f"lilchat: could not start searxng: {e}", file=sys.stderr, flush=True)
        return None


def _wait_for(url: str, proc, seconds: float) -> bool:
    import proxy                                # lazy: proxy imports this module
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proxy.port_open(url, 0.5):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.25)
    return False


def _idle_stop():
    """Fired once, IDLE_SECONDS after the last search."""
    global _timer
    with _lock:
        _timer = None
        if _proc is None or not _we_started:
            return
        print(f"lilchat: SearXNG idle for {IDLE_SECONDS}s — stopping it", flush=True)
    stop()


def touch() -> None:
    """Mark a search: re-arm the idle timer."""
    global _timer
    if not _we_started:
        return
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(IDLE_SECONDS, _idle_stop)
        _timer.daemon = True
        _timer.start()


def start(settings: dict, wait: float = START_WAIT) -> bool:
    """Start SearXNG if it is not already answering. True when it is usable."""
    global _proc, _we_started, _last_error
    import proxy

    url = (settings or {}).get("searxngUrl") or ""
    if not url:
        _last_error = "no SearXNG URL set"
        return False
    if proxy.port_open(url, 0.4):
        return True                      # already running: ours not needed

    if not (settings or {}).get("autoStartSearxng", True):
        _last_error = "SearXNG is not running (auto-start is off)"
        return False

    with _lock:
        if _proc is not None and _proc.poll() is None:
            return True                  # a start is already underway
        exe = find_searxng()
        if not exe:
            _last_error = "searxng is not installed (looked in PATH and ~/.local/bin)"
            print("lilchat: searxng not found — search stays off", flush=True)
            return False

        conf = ensure_searxng_settings(url)
        pinned = searxng_pins_settings(exe)
        if pinned:
            conf = None                  # the wrapper picks its own settings
        print(f"lilchat: starting searxng on first search ({exe})", flush=True)
        proc = _spawn(exe, url, conf)
        if proc is None:
            _last_error = "could not start searxng"
            return False
        _proc = proc
        _we_started = True

    ok = _wait_for(url, proc, wait)
    if not ok and proc.poll() is not None and not pinned:
        # Died with our settings; a wrapper may only accept its own.
        with _lock:
            print("lilchat: searxng exited with our settings; retrying with its own",
                  file=sys.stderr, flush=True)
            proc = _spawn(exe, url, None)
            _proc = proc
        ok = _wait_for(url, proc, wait) if proc else False

    if ok:
        touch()
        _last_error = ""
        print("lilchat: SearXNG ready", flush=True)
    else:
        _last_error = "SearXNG did not come up in time"
        print("lilchat: SearXNG did not come up; search may be unavailable",
              file=sys.stderr, flush=True)
    return ok


def ensure(settings: dict) -> tuple[bool, str]:
    """For a search about to run: make sure it can be answered."""
    ok = start(settings)
    if ok:
        touch()
    return ok, _last_error


def is_running() -> bool:
    return _proc is not None and _proc.poll() is None and _we_started


def stop() -> None:
    """Stop the process we started. Someone else's SearXNG is never touched."""
    global _proc, _we_started, _timer
    with _lock:
        proc, ours = _proc, _we_started
        _proc, _we_started = None, False
        if _timer is not None:
            _timer.cancel()
            _timer = None
    if not ours or proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
