#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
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
import attachments
import searxng_manager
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
_stopped = False
_wake_r = None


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


# ── native splash ────────────────────────────────────────────────────────
_splash = None          # keep a reference: PyObjC windows are freed without one
_splash_hint = None     # the "Loading…" label, so a slow start can explain
_splash_timer = None
SPLASH_HINT_SECONDS = 15


def show_splash() -> bool:
    """A small AppKit window shown immediately, before WebKit exists.

    The page's own loading sheet cannot appear until WKWebView has started,
    which on a cold start is several seconds of dark window. This is plain
    AppKit, so it is on screen in well under a second: a centred wordmark, a
    thin spinner and "Loading…", in the theme's colours, with nothing loaded
    from disk. It is hidden as soon as the page has loaded.
    """
    global _splash
    try:
        from AppKit import (NSApplication, NSBackingStoreBuffered, NSColor, NSFont,
                            NSMakeRect, NSTextField, NSView, NSWindow,
                            NSWindowStyleMaskBorderless, NSProgressIndicator,
                            NSProgressIndicatorStyleSpinning, NSControlSizeSmall)
    except Exception as e:                     # no PyObjC: no splash, no harm
        print(f"lilchat: no native splash ({e})", file=sys.stderr, flush=True)
        return False
    try:
        NSApplication.sharedApplication()
        dark = os_prefers_dark()
        bg = (0.067, 0.067, 0.063, 1.0) if dark else (0.941, 0.937, 0.929, 1.0)
        fg = (0.922, 0.922, 0.918, 1.0) if dark else (0.094, 0.094, 0.09, 1.0)
        dim = (0.604, 0.6, 0.588, 1.0) if dark else (0.42, 0.416, 0.404, 1.0)

        width, height = 340, 176
        win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, width, height), NSWindowStyleMaskBorderless,
            NSBackingStoreBuffered, False)
        win.setLevel_(3)                       # floats above other windows
        win.setOpaque_(False)
        win.setBackgroundColor_(NSColor.clearColor())
        # Centre it ourselves in the usable screen area: -centerWindow: also
        # accounts for the shadow and lands slightly off, which shows on a
        # small panel like this one.
        from AppKit import NSScreen
        place = (win.screen() or NSScreen.mainScreen()).visibleFrame()
        win.setFrameOrigin_((place.origin.x + (place.size.width - width) / 2,
                             place.origin.y + (place.size.height - height) / 2))

        # Rounded, themed panel drawn by the content view's layer.
        content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
        content.setWantsLayer_(True)
        content.layer().setBackgroundColor_(
            NSColor.colorWithCalibratedRed_green_blue_alpha_(*bg).CGColor())
        content.layer().setCornerRadius_(14.0)
        content.layer().setMasksToBounds_(True)
        win.setContentView_(content)

        def centred(text, top, size, colour, weight=0.0):
            """A label centred horizontally in the panel."""
            field = NSTextField.alloc().initWithFrame_(
                NSMakeRect(0, height - top - size - 10, width, size + 10))
            field.setStringValue_(text)
            field.setAlignment_(1)             # NSCenterTextAlignment
            field.setBezeled_(False)
            field.setDrawsBackground_(False)
            field.setEditable_(False)
            field.setSelectable_(False)
            field.setFont_(NSFont.systemFontOfSize_weight_(size, weight)
                           if weight else NSFont.systemFontOfSize_(size))
            field.setTextColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(*colour))
            field.setWantsLayer_(True)
            field.layer().setContentsScale_(2.0)
            content.addSubview_(field)
            return field

        centred("lilchat", 56, 22, fg, weight=0.23)      # wordmark, medium
        global _splash_hint, _splash_timer
        _splash_hint = centred("Loading…", 106, 11, dim)
        # If the page has not taken over after 15 s, say where the log is.
        _splash_timer = threading.Timer(SPLASH_HINT_SECONDS, _splash_slow)
        _splash_timer.daemon = True
        _splash_timer.start()

        # A thin indeterminate spinner, centred under the wordmark.
        spinner = NSProgressIndicator.alloc().initWithFrame_(
            NSMakeRect((width - 16) / 2, height - 96, 16, 16))
        spinner.setStyle_(NSProgressIndicatorStyleSpinning)
        spinner.setControlSize_(NSControlSizeSmall)
        spinner.setDisplayedWhenStopped_(True)
        content.addSubview_(spinner)
        spinner.startAnimation_(None)

        win.orderFrontRegardless()
        _splash = win
        # Log the geometry: "centred" is a claim worth checking, and a
        # screenshot needs a screen-recording permission the app should not ask
        # for. Screen and window frames are in points, origin bottom-left.
        try:
            frame = win.frame()
            dx = (frame.origin.x + frame.size.width / 2) - (
                place.origin.x + place.size.width / 2)
            dy = (frame.origin.y + frame.size.height / 2) - (
                place.origin.y + place.size.height / 2)
            print(f"lilchat: splash {int(width)}x{int(height)} shown, "
                  f"offset from screen centre {dx:+.0f},{dy:+.0f} pt", flush=True)
        except Exception:
            print("lilchat: splash shown", flush=True)
        return True
    except Exception as e:
        print(f"lilchat: splash failed ({e})", file=sys.stderr, flush=True)
        _splash = None
        return False


def _splash_slow() -> None:
    """Fired once, 15 s after the splash appears, if it is still up."""
    label = _splash_hint
    if label is None or _splash is None:
        return
    text = "Still loading — see ~/Library/Logs/lilchat/lilchat.log"
    try:
        label.performSelectorOnMainThread_withObject_waitUntilDone_(
            b"setStringValue:", text, False)
    except Exception:
        pass


def hide_splash(*_args) -> None:
    """Hide the splash from whichever thread pywebview calls this on.

    AppKit window work must happen on the main thread: ordering the window out
    from pywebview's event thread trips an assertion inside window management
    and kills the app (it did, before this guard).
    """
    global _splash, _splash_hint, _splash_timer
    win = _splash
    if _splash_timer is not None:
        _splash_timer.cancel()
        _splash_timer = None
    if win is None:
        return
    try:
        from Foundation import NSThread
        if NSThread.isMainThread():
            win.orderOut_(None)
        else:
            win.performSelectorOnMainThread_withObject_waitUntilDone_(b"orderOut:", None, True)
        print("lilchat: splash hidden", flush=True)
    except Exception as e:
        print(f"lilchat: could not hide the splash ({e})", file=sys.stderr, flush=True)
    finally:
        _splash = None
        _splash_hint = None


def os_prefers_dark() -> bool:
    """macOS appearance, so the window frame behind the page matches the UI.

    Without this the window is white for the half-second before the page's
    own paint, which reads as a flash on a dark setup.
    """
    try:
        out = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"],
                             capture_output=True, text=True, timeout=2).stdout
        return "dark" in out.strip().lower()
    except Exception:
        return False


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


def ensure_searxng_config(settings: dict) -> None:
    """Write lilchat's SearXNG config at launch, without starting anything.

    The process itself is started lazily by searxng_manager on the first
    search, so a chat-only session never pays for a search engine.
    """
    url = (settings or {}).get("searxngUrl") or ""
    if not url:
        return
    try:
        path = searxng_manager.ensure_searxng_settings(url)
        print(f"lilchat: SearXNG config ready at {path} (not started)", flush=True)
    except OSError as e:
        print(f"lilchat: could not write the SearXNG config: {e}", file=sys.stderr, flush=True)


def install_signal_handlers() -> None:
    """Stop cleanly on SIGTERM/SIGINT, even inside Cocoa's run loop.

    A Python-level signal handler only runs between bytecode instructions, and
    an app parked in NSApplication's event loop can go a long time without
    executing any — which is why `kill` sometimes left the bundled engine
    running. Python's C-level handler, however, always writes the signal number
    to the fd registered with set_wakeup_fd; a thread blocking on the other end
    of that pipe does the work. No polling, no polling interval.
    """
    global _wake_r
    import socket
    try:
        r, w = socket.socketpair()
        r.setblocking(True)
        w.setblocking(False)
        signal.set_wakeup_fd(w.fileno(), warn_on_full_buffer=False)
        _wake_r = (r, w)          # keep both alive for the process lifetime

        def watch():
            while True:
                try:
                    data = r.recv(8)
                except OSError:
                    continue
                if not data:
                    continue
                sig = data[0]
                print(f"lilchat: signal {sig} — stopping", flush=True)
                try:
                    cleanup()
                finally:
                    os._exit(0)

        threading.Thread(target=watch, name="lilchat-signal", daemon=True).start()

        def _nothing(signum, frame):   # replaced by the wakeup fd
            return None

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, _nothing)
        print("lilchat: signal handling ready", flush=True)
    except Exception as e:                      # noqa: BLE001
        print(f"lilchat: could not install signal handlers ({e})",
              file=sys.stderr, flush=True)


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
    searxng_manager.stop()          # only the one we started; never yours
    print("lilchat: stopped", flush=True)


# ── JS bridge ────────────────────────────────────────────────────────────
# pywebview validates every filter before opening the dialog (its own
# parse_file_type: a description of letters and spaces, then extensions), and a
# bad one raises inside the bridge call, which the page sees as "nothing
# happened". tests/test_picker_api.py runs each filter through that validator.
SAVE_FILE_TYPES = ("JSON files (*.json)",)


def mixed_open_panel() -> list[str] | None:
    """One macOS open panel that takes files, folders, or both at once.

    pywebview's create_file_dialog is either files or folders, so this asks
    NSOpenPanel directly. Like pywebview, the panel runs on the main thread
    (runModal blocks its thread) and this side waits on a semaphore; bridge
    calls arrive on a worker thread. No type filter: folders must stay
    pickable, and anything unreadable is reported by name after the pick.
    """
    from AppKit import NSFileHandlingPanelOKButton, NSOpenPanel
    from PyObjCTools import AppHelper

    picked: list[str] = []

    def run():
        try:
            panel = NSOpenPanel.openPanel()
            panel.setTitle_("Attach files or folders")
            panel.setMessage_("Pick files, folders, or both. Folders are searched for readable files.")
            panel.setPrompt_("Attach")
            panel.setCanChooseFiles_(True)
            panel.setCanChooseDirectories_(True)
            panel.setAllowsMultipleSelection_(True)
            panel.setCanCreateDirectories_(False)
            panel.setResolvesAliases_(True)
            if panel.runModal() == NSFileHandlingPanelOKButton:
                picked.extend(str(u.path()) for u in panel.URLs())
        finally:
            done.release()

    done = threading.Semaphore(0)
    if threading.current_thread() is threading.main_thread():
        run()
    else:
        AppHelper.callAfter(run)
        done.acquire()
    return picked or None


def merge_folder_walks(walks: list[dict]) -> dict | None:
    """One review list for the folders picked together; None if none were."""
    if not walks:
        return None
    if len(walks) == 1:
        return walks[0]
    files: list[dict] = []
    skipped: list[dict] = []
    cut_off = False
    for walk in walks:
        head = os.path.basename(str(walk.get("root") or "").rstrip(os.sep)) or "folder"
        for item in walk.get("files", []):
            if len(files) >= attachments.MAX_FILES:
                cut_off = True
                break
            files.append({**item, "name": f"{head}/{item['name']}"})
        for item in walk.get("skipped", []):
            skipped.append({**item, "name": f"{head}/{item['name']}"})
        cut_off = cut_off or bool(walk.get("cut_off"))
    total = sum(f.get("chars") or 0 for f in files)
    tokens = (max(1, round(total / 4)) if any(f.get("chars") for f in files) else 0) \
        + sum(f.get("tokens") or 0 for f in files if f.get("image"))
    return {"root": f"{len(walks)} folders", "files": files, "skipped": skipped,
            "chars": total, "tokens": tokens, "cut_off": cut_off}


class Api:
    """Only what the page cannot do itself: the native dialogs.

    The pickers return text the user selected in a real macOS dialog. There is
    no endpoint that reads a path on request: the only paths lilchat ever opens
    are the ones this dialog hands back.
    """

    def __init__(self):
        self.window = None
        # Paths the dialogs handed back. ocr_pdf and pdf_pages only ever open
        # one of these: a path the user picked, never one the page names.
        self._picked: set[str] = set()

    def _window(self):
        window = self.window or webview.active_window()
        if window is None:
            raise RuntimeError("no window")
        return window

    def pick_any(self):
        """One dialog -> files read, folders as a reviewable list.

        Text, PDF, Word and pictures are read here (sizes capped). A PDF with
        no text layer comes back in pendingOcr; the page asks the user and
        then calls ocr_pdf() with that same path. Folders are only listed —
        the page shows them with checkboxes before anything is attached.
        """
        paths = mixed_open_panel()
        if not paths:
            return {"files": [], "skipped": [], "pendingOcr": [], "folder": None,
                    "cancelled": True}
        files = [q for q in paths if not os.path.isdir(q)]
        folders = [q for q in paths if os.path.isdir(q)]
        self._picked.update(files)
        out = {**attachments.gather(files), "cancelled": False}
        out["folder"] = merge_folder_walks([attachments.walk_folder(q) for q in folders])
        return out

    def ocr_pdf(self, path: str, name: str = ""):
        """Read a scanned PDF the picker returned; progress goes to the busy bar."""
        if not isinstance(path, str) or path not in self._picked or not os.path.isfile(path):
            return {"files": [], "skipped": [{"name": str(name or path), "reason": "not a file you picked"}],
                    "pendingOcr": [], "chars": 0, "tokens": 0}
        return attachments.read_ocr(path=path, name=os.path.basename(path))

    def pdf_pages(self, path: str, name: str = "", pages=None):
        """Render chosen pages of a picked PDF as pictures for a vision model."""
        if not isinstance(path, str) or path not in self._picked or not os.path.isfile(path):
            return {"images": [], "error": "not a file you picked"}
        return attachments.read_pdf_pages(path=path, name=os.path.basename(path), pages=pages)

    def docx_pictures(self, path: str, name: str = ""):
        """Pictures embedded in a picked Word file, for a vision model."""
        if not isinstance(path, str) or path not in self._picked or not os.path.isfile(path):
            return {"images": [], "error": "not a file you picked"}
        return attachments.read_docx_pictures(path=path, name=os.path.basename(path))

    def reveal_log(self):
        """Show the log in Finder — used by the "still loading" hint."""
        path = str(store.logs_dir())
        subprocess.run(["/usr/bin/open", path], check=False)
        return path

    def save_file(self, filename: str, content: str):
        window = self.window or webview.active_window()
        if window is None:
            raise RuntimeError("no window")
        result = window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=filename,
            file_types=SAVE_FILE_TYPES,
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
        # The window is painted before the page is: give it the app's own
        # colour, so a cold WebKit start shows the theme, not white.
        "background_color": "#111110" if os_prefers_dark() else "#f0efed",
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
    global _server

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

    ensure_searxng_config(settings)

    threading.Thread(target=_server.serve_forever, name="lilchat-http", daemon=True).start()

    api = Api()
    # Splash first (AppKit, instant), then the WebView that takes seconds.
    show_splash()
    window = webview.create_window(**window_kwargs(settings, api))
    api.window = window
    window.events.loaded += hide_splash

    def on_closing(*_args):
        hide_splash()
        save_geometry(window)
        # Quitting from the menu or Cmd+Q ends the process inside Cocoa's run
        # loop; Python's atexit/finally may never run. Stop what we started
        # here, while we still can.
        searxng_manager.stop()
        if _server is not None:
            try:
                _server.shutdown()
            except Exception:
                pass
        return True     # let the close proceed

    window.events.closing += on_closing

    atexit.register(cleanup)
    install_signal_handlers()

    try:
        webview.start(gui="cocoa")
    finally:
        cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
