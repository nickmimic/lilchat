#!/usr/bin/env python3
"""lilchat.app — the native macOS shell.

A thin wrapper, not a second app:

* the existing HTTP server (proxy.py) runs in a background thread on a fixed
  port, exactly as it does under start.command;
* the window is a WKWebView pointed at http://localhost:8889/ and nothing else;
* settings.json remembers window size/position between launches;
* SearXNG is located without relying on the Finder's minimal PATH, started if
  it is not already listening, and stopped again when lilchat quits.

The only dependency beyond the Python standard library is pywebview.
"""

from __future__ import annotations

import atexit
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse

import webview

import proxy
import store

PORT = proxy.PORT

# Finder-launched apps get PATH=/usr/bin:/bin:/usr/sbin:/sbin, so Homebrew and
# pipx locations have to be looked up explicitly.
SEARXNG_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/opt/local/bin",
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/bin"),
)

_server = None
_searxng = None
_searxng_log = None
_stopped = False


def setup_logging() -> None:
    """A windowed app has no terminal. Send stdout/stderr to a log file so a
    launch failure is diagnosable — and so logging can never block on a pipe
    nobody is reading."""
    if not getattr(sys, "frozen", False):
        return
    try:
        log_dir = store.logs_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        f = open(log_dir / "lilchat.log", "a", buffering=1, encoding="utf-8")
        os.dup2(f.fileno(), 1)
        os.dup2(f.fileno(), 2)
        sys.stdout = sys.stderr = f
    except OSError:
        pass


# ── small helpers ────────────────────────────────────────────────────────
def _osa(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def alert(title: str, message: str, critical: bool = False) -> None:
    """Native dialog. pywebview cannot show one before a window exists, and
    osascript works from the main thread before NSApplication starts."""
    kind = "critical" if critical else "warning"
    script = f'display alert "{_osa(title)}" message "{_osa(message)}" as {kind}'
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], timeout=300, check=False)
    except Exception:
        print(f"{title}: {message}", file=sys.stderr, flush=True)


def search_path() -> str:
    parts = [p for p in SEARXNG_DIRS if os.path.isdir(p)]
    parts.append(os.environ.get("PATH", ""))
    return os.pathsep.join(p for p in parts if p)


def find_searxng() -> str | None:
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
    Detect it so we don't spend 10 s starting against a config that is
    silently replaced."""
    try:
        with open(exe, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(2048)
    except OSError:
        return False
    return "SEARXNG_SETTINGS_PATH" in head


def ensure_searxng(settings: dict):
    """Reuse a running instance, else start one. Returns the Popen we own, or
    None when nothing was started."""
    global _searxng_log
    url = settings.get("searxngUrl") or ""
    if not url or not settings.get("autoStartSearxng", True):
        return None
    if proxy.port_open(url, 0.5):
        print(f"lilchat: SearXNG already listening at {url}", flush=True)
        return None

    exe = find_searxng()
    if not exe:
        print("lilchat: searxng not found — search stays off "
              "(chat and URL fetch still work)", flush=True)
        return None

    conf = ensure_searxng_settings(url)
    pinned = searxng_pins_settings(exe)
    if pinned:
        print(f"lilchat: {exe} pins its own SEARXNG_SETTINGS_PATH; using that. "
              f"lilchat's copy is at {conf} (unused until the pin is removed).", flush=True)
        conf = None
    else:
        print(f"lilchat: starting {exe} (settings: {conf})", flush=True)
    _searxng_log = open(store.searxng_log_path(), "ab", buffering=0)
    proc = _spawn_searxng(exe, url, conf)
    if proc is None:
        return None

    # Wait up to 10s for the port; keep the window responsive afterwards.
    for _ in range(20):
        if proxy.port_open(url, 0.5):
            print("lilchat: SearXNG ready", flush=True)
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.5)

    # A wrapper script that hardcodes SEARXNG_SETTINGS_PATH ignores ours; if
    # that attempt died, try once with the wrapper's own settings.
    if proc.poll() is not None and not pinned:
        print("lilchat: SearXNG exited with our settings; retrying with its own",
              file=sys.stderr, flush=True)
        proc = _spawn_searxng(exe, url, None)
        for _ in range(20):
            if proxy.port_open(url, 0.5):
                print("lilchat: SearXNG ready (own settings)", flush=True)
                return proc
            if proc is None or proc.poll() is not None:
                break
            time.sleep(0.5)

    print("lilchat: SearXNG did not come up; search may be unavailable",
          file=sys.stderr, flush=True)
    return proc


def _spawn_searxng(exe: str, url: str, conf: str | None):
    env = dict(os.environ)
    env["PATH"] = search_path()
    if conf:
        env["SEARXNG_SETTINGS_PATH"] = conf
    else:
        env.pop("SEARXNG_SETTINGS_PATH", None)
    try:
        return subprocess.Popen(
            [exe],
            stdin=subprocess.DEVNULL,
            stdout=_searxng_log,
            stderr=subprocess.STDOUT,
            cwd=os.path.expanduser("~"),
            env=env,
            start_new_session=True,   # own process group, so we can stop it cleanly
        )
    except OSError as e:
        print(f"lilchat: could not start searxng: {e}", file=sys.stderr, flush=True)
        return None


# Only engines tested to answer on a normal home connection. DuckDuckGo,
# Google, Yahoo and Google CSE carry most queries; bing is kept at a lower
# weight because it is easily skewed by the exit region; wikipedia is a
# reliable long tail. Everything else is left out on purpose — a full default
# engine set spends most of its time hitting CAPTCHAs and timeouts.
SEARXNG_ENGINES = (
    "duckduckgo", "google", "yahoo", "google cse", "bing", "wikipedia",
)


def ensure_searxng_settings(url: str) -> str:
    """Write lilchat's own SearXNG config once, with a per-install secret.

    Kept in Application Support, so a reinstall or an update does not rotate
    the secret and the user's own ~/searxng stays untouched.
    """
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

    if path.exists():
        return str(path)

    try:
        port = urllib.parse.urlsplit(url if "//" in url else "//" + url).port or 8888
    except ValueError:
        port = 8888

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
        "general:",
        '  contact_url: "mailto:lilchat@localhost"',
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


def stop_searxng(proc) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()


def cleanup() -> None:
    """Stop the server and anything we started. Safe to call twice."""
    global _stopped
    if _stopped:
        return
    _stopped = True
    if _server is not None:
        try:
            _server.shutdown()
            _server.server_close()
        except Exception:
            pass
    stop_searxng(_searxng)
    if _searxng_log is not None:
        try:
            _searxng_log.close()
        except OSError:
            pass
    print("lilchat: stopped", flush=True)


# ── JS bridge ────────────────────────────────────────────────────────────
class Api:
    """Only what the page cannot do itself: a real Save dialog."""

    def __init__(self):
        self.window = None

    def save_file(self, filename: str, content: str):
        window = self.window or webview.active_window()
        if window is None:
            raise RuntimeError("no window")
        result = window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=filename,
            file_types=("JSON files (*.json)",),
        )
        if not result:
            return None                      # user cancelled
        path = result[0] if isinstance(result, (list, tuple)) else result
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path


# ── window ───────────────────────────────────────────────────────────────
def window_kwargs(settings: dict, api: Api) -> dict:
    w = settings.get("window") or {}
    kw = {
        "title": "lilchat",
        "url": f"http://localhost:{PORT}/",
        "width": int(w.get("width") or 1180),
        "height": int(w.get("height") or 820),
        "min_size": (760, 520),
        "js_api": api,
        "text_select": True,   # pywebview 6 disables selection by default
    }
    if isinstance(w.get("x"), int) and isinstance(w.get("y"), int):
        kw["x"] = w["x"]
        kw["y"] = w["y"]
    return kw


def save_geometry(window) -> None:
    try:
        s = store.load_settings()
        s["window"] = {
            "width": int(window.width),
            "height": int(window.height),
            "x": int(window.x),
            "y": int(window.y),
        }
        store.save_settings(s)
    except Exception as e:
        print(f"lilchat: could not save window geometry: {e}", file=sys.stderr, flush=True)


def main() -> int:
    global _server, _searxng

    setup_logging()
    store.ensure_layout()
    settings = store.load_settings()

    bind = "" if settings.get("lanAccess", True) else "127.0.0.1"
    try:
        _server = proxy.Server((bind, PORT), proxy.Handler)
    except OSError as e:
        print(f"lilchat: cannot bind port {PORT}: {e}", file=sys.stderr, flush=True)
        alert(
            "lilchat can't start",
            f"Port {PORT} is already in use.\n\n"
            "Quit the other copy of lilchat (or whatever holds the port) and try again.\n\n"
            f"{e}",
            critical=True,
        )
        return 1

    print(f"lilchat: listening on {'all interfaces' if bind == '' else bind}:{PORT}", flush=True)

    _searxng = ensure_searxng(settings)

    threading.Thread(target=_server.serve_forever, name="lilchat-http", daemon=True).start()

    api = Api()
    window = webview.create_window(**window_kwargs(settings, api))
    api.window = window

    def on_closing(*_args):
        save_geometry(window)
        # Quitting from the menu or Cmd+Q ends the process inside Cocoa's run
        # loop; Python's atexit/finally may never run. Stop what we started
        # here, while we still can.
        stop_searxng(_searxng)
        if _server is not None:
            try:
                _server.shutdown()
            except Exception:
                pass
        return True     # let the close proceed

    window.events.closing += on_closing

    atexit.register(cleanup)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: sys.exit(0))
        except (ValueError, OSError):
            pass

    try:
        webview.start(gui="cocoa")
    finally:
        cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
