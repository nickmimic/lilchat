# lilchat

A small chat window for a local model. The UI is one HTML file; the server is
Python's standard library plus pywebview for the window. No npm, no bundler, no
CDN scripts, nothing added to the model's context that you did not configure.

## What's in the folder

| File | What it does |
| --- | --- |
| `app.py` | The desktop app: WKWebView window, port check, HTTP server thread, SearXNG lifecycle |
| `proxy.py` | The server: serves the UI, relays LLM / search / page fetch, and stores chats under `/api/*` |
| `store.py` | Atomic JSON storage in Application Support |
| `chat.html` | The whole UI |
| `lilchat.spec`, `build_app.sh` | Build `dist/lilchat.app` with PyInstaller |
| `start.command` | Development launcher: server + your browser, no native window |
| `SKILL.md` | Example skill file (for the modes feature in the next phase) |

## Build and run

One-time setup:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python pywebview pyinstaller
```

Build the app (arm64, ad-hoc signed, no Apple account needed):

```bash
./build_app.sh
open dist/lilchat.app
```

First launch opens Settings automatically. Enter the model name your server
expects — for `mlx_lm.server` that is the full model path. Save.

Rebuild after changing Python or the UI; `build_app.sh` wipes `build/` and
`dist/` first so nothing stale survives.

## Development

```bash
./start.command
```

starts `proxy.py` and opens `http://localhost:8889/` in your browser. Same
server, same data, no window. `Ctrl+C` stops it.

## Where things live

```
~/Library/Application Support/lilchat/
  settings.json          config + API keys (mode 0600)
  chats/index.json       the light list loaded at startup
  chats/<chatId>.json    one file per chat, loaded when opened
~/Library/Logs/lilchat/
  lilchat.log            server + startup log (the app has no terminal)
  searxng.log            only when lilchat started SearXNG itself
```

Writes are atomic: temp file, fsync, rename. A crash cannot truncate a chat.
A corrupt chat file is moved aside as `*.corrupt-<timestamp>`, never deleted.

## Settings

- **LLM server** — anything OpenAI-compatible, default `http://localhost:8086`.
- **Claude / OpenAI keys** — stored in `settings.json`, added to requests by the
  server. The page only ever learns whether a key is set. LAN devices cannot
  read or change keys.
- **Provider, model, system prompt** — used for new messages. These move into
  per-mode settings in the next phase.
- **SearXNG URL and auto-start** — on launch, lilchat reuses a running instance,
  otherwise starts `searxng` if it can find it, otherwise leaves search off.
  It stops SearXNG again on quit if it was the one that started it.
- **Allow other devices on my network** — default on. Turn it off to bind to
  `127.0.0.1` only. Takes effect on the next launch.
- **Chats** — Export uses a real Save dialog; Import accepts a lilchat export or
  a Claude.ai `conversations.json`.

## Network

The server listens on `http://<mac-ip>:8889/` when LAN access is on. Other
devices can use the full UI, but `/api/*` requests must come from the app's own
origin, and requests from other machines get keys masked and cannot change them.
macOS asks for local-network permission the first time; allow it if you want LAN
access.

## Quitting

Cmd+Q or closing the window stops the server and any SearXNG process lilchat
started. Your model server keeps running in its own window.

## Limits

Apple Silicon only. Port 8889 is fixed by design. Unsigned builds are fine for
your own Mac; sharing the `.app` with someone else needs the signing and
notarization steps in Phase 4.
