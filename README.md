# lilchat

A small chat window for a local model. The UI is one HTML file; the server is
Python's standard library plus pywebview for the window. No npm, no bundler, no
CDN scripts, nothing added to the model's context that you did not configure.

## What's in the folder

| File | What it does |
| --- | --- |
| `app.py` | The desktop app: WKWebView window, port check, HTTP server thread, SearXNG lifecycle |
| `proxy.py` | The server: serves the UI, relays LLM / search / page fetch, stores modes and chats under `/api/*` |
| `store.py` | Atomic JSON storage in Application Support |
| `chat.html` | The whole UI: mode sidebar, chat sidebar, composer, mode editor, settings |
| `searxng_manager.py` | Starts SearXNG on the first search, stops it when idle |
| `tests/`, `run_tests.sh` | The suites; `build_app.sh` refuses to build if any fail |
| `lilchat.spec`, `build_app.sh` | Build `dist/lilchat.app` with PyInstaller |
| `start.command` | Development launcher: server + your browser, no native window |
| `SKILL.md` | Example skill file (skills arrive in the next phase) |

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

First launch creates two modes. If you had a provider, model, or system prompt
in an older lilchat, they move into **Casual** so nothing changes; otherwise
open the mode editor and set a model.

Rebuild after changing Python or the UI; `build_app.sh` wipes `build/` and
`dist/` first so nothing stale survives.

## Development

```bash
./start.command
```

starts `proxy.py` and opens `http://localhost:8889/` in your browser. Same
server, same data, no window. `Ctrl+C` stops it, and stops a SearXNG it started.

Run the tests:

```bash
./run_tests.sh          # every suite, one line each, non-zero exit on failure
```

Every navigation and local write is timed and written to the app log as
`timing open-chat  ui: mode-click@…  chat-loaded@…  rendered@…` plus the
slowest requests of that step, so a slow click can be diagnosed from
`~/Library/Logs/lilchat/lilchat.log` without devtools.

`build_app.sh` runs them first and refuses to build when anything fails. The
suites cover the security invariants (no CORS, foreign Host/Origin → 403,
writes need `X-Lilchat`, `settings.json` 0600), the settings/modes/chats API,
the search pipeline against stub providers, skills and the guide, and the lazy
SearXNG start/stop. Nothing touches your real data: each suite gets a
throwaway directory.

## Modes

The mode sidebar on the left lists modes. Clicking one opens its most recent
chat in the chat sidebar; clicking the active mode folds that sidebar away.

- **+ Add** creates a mode. Hover a mode for the pencil, or drag a mode up and
  down to reorder.
- A mode owns: provider, model, search on/off, thinking, max tokens, and a
  system prompt. Nothing else is sent to the model.
- **Model** is a dropdown filled from the provider (`/v1/models`, fetched
  server-side with the saved key). If detection fails the editor says why and
  lets you type an id instead.
- **Search** runs the mode's searches for every message and shows the cleaned
  query plus the result titles and domains above the answer. Official domains
  come first, with at most two results from any one site among the three sent
  to the model. When at least two authoritative results exist (`.gov`, wire
  services, reference sites) only those are sent: a blog repeating last
  quarter's numbers is worse than no result, because the model quotes it. Each
  result in the prompt carries its domain (`[2] bls.gov — …`).
- **Thinking** hides itself for Claude, which has no equivalent switch.
- **Read the top result's page** — per mode, off by default except in **Search**.
  When on, lilchat fetches the best result for the query, keeps about 3,000
  characters of its text and adds it after the snippets, so figures are in the
  prompt and not just the headline. The search note says which page was read
  (`Read bls.gov page (~750 tokens)`). If the page cannot be read the note gives
  the real reason and the URL — `Not read: bls.gov blocked the request (HTTP
  403) — snippets only` — rather than "no readable text". A site that answers
  401/403/429 is remembered for the session, and one more result from a
  *different* domain is tried before falling back to snippets.
- **Skills** — attach `.md`/`.txt` files in the editor. The text is copied into
  the mode, sent with every message under a one-line label, and counted in
  tokens (~characters ÷ 4). Past ~2,000 tokens the editor warns: large prompts
  slow local models and crowd out the conversation.
- **Reply length** — every answer carries its token count (reported by the
  model when it says, otherwise estimated) and, if the model hit the mode's
  max tokens, a note with **Continue** that sends one more "Continue" turn.
  The editor's optional “Tell the model its length limit” appends a single
  sentence such as “Keep replies under about 614 words.”
- **Delete** asks whether the mode's chats move to another mode or go with it.
- Built in: **Casual**, **Search** (512 max tokens) and **Getting Started**, a
  guide mode whose chat is display-only — nothing in it is ever sent to a
  model. It can be deleted; Settings → Restore Getting Started brings it back.

### Chats and folders

The chat sidebar lists only the active mode's chats. **Edit** beside the mode
name (or the `Provider · model` text in the header) opens that mode in the
editor; hovering a chat gives rename, move, delete.

Saving, deleting, restoring and importing dim the window and block input until
they finish ("Saving…", "Deleting…"), so a second click cannot start a second
copy of the same operation. The overlay always clears, including on failure,
and the error is shown in the chat.

While a reply streams the view follows only while you are at the bottom;
scrolling up stops it and shows a **Latest** button that jumps back and
resumes following.

**+ Folder** groups chats inside a mode. Drag a chat onto a folder, or use
📁 on the chat and pick a folder. Folders collapse (the state is remembered),
can be renamed, and deleting one puts its chats back in the main list — it
never deletes a chat. Chats outside folders stay under Today / Earlier, at
most 20 drawn until you press “Show more”.

## Where things live

```
~/Library/Application Support/lilchat/
  settings.json          config + API keys (mode 0600)
  modes.json             modes, folders and their order
  chats/index.json       the light list loaded at startup
  chats/<chatId>.json    one file per chat, loaded when opened
  searxng/settings.yml   written by lilchat: short engine list, JSON on
  searxng/secret_key     per-install SearXNG secret (0600)
~/Library/Logs/lilchat/
  lilchat.log            server, startup and `timing …` lines (no terminal)
  searxng.log            only when lilchat started SearXNG itself
```

Writes are atomic: temp file, fsync, rename. A crash cannot truncate a chat.
A corrupt chat file is moved aside as `*.corrupt-<timestamp>`, never deleted.

## Settings

- **LLM server** — anything OpenAI-compatible, default `http://localhost:8086`.
- **Claude / OpenAI keys** — stored in `settings.json`, added to requests by the
  server. The page only ever learns whether a key is set. LAN devices cannot
  read or change keys.
- **SearXNG URL and auto-start** — on launch, lilchat reuses a running instance,
  otherwise starts `searxng` if it can find it, otherwise leaves search off.
  It stops SearXNG again on quit if it was the one that started it.
- **Region / language** — sent as SearXNG's `language` and as the provider's
  country/language (`en-US` by default). This is what stops Bing from returning
  Japanese dictionary pages for an English query.
- **Search API (optional)** — Brave, Tavily or Serper. With a key saved the
  query goes there first and SearXNG takes over if it errors or returns nothing.
  Keys follow the same rules as the model keys: stored in `settings.json`
  (0600), never sent to the page, not editable from other devices.
- **Test search** runs one query through whatever is configured and reports the
  backend, the count and the first title.
- **Allow other devices on my network** — default on. Turn it off to bind to
  `127.0.0.1` only. Takes effect on the next launch.
- **Chats** — Export uses a real Save dialog. Import accepts a lilchat export or
  a Claude.ai `conversations.json`, asks which mode to file everything under,
  keeps existing chats, and skips duplicates.

## Network

The server listens on `http://<mac-ip>:8889/` when LAN access is on. Other
devices can use the full UI, but `/api/*` requests must come from the app's own
origin, and requests from other machines get keys masked and cannot change them.
macOS asks for local-network permission the first time; allow it if you want LAN
access.

## Search engine lifecycle

SearXNG does not run at launch. It starts on the first search that needs it
(or when you open a search-enabled mode, which warms it in the background) and
stops itself after ten minutes without a search. On that first search the
status line says **Starting search…**.

- A SearXNG already listening on the configured port is used as-is and never
  stopped by lilchat — that is the development override, e.g. run the system
  `searxng` yourself and leave it up.
- `LILCHAT_SEARXNG_IDLE=15` shortens the idle window (seconds) for testing.
- The idle timer is one armed timer, re-armed per search — nothing polls.

## Quitting

Cmd+Q or closing the window stops the server and any SearXNG process lilchat
started. Your model server keeps running in its own window.

## Limits

Apple Silicon only. Port 8889 is fixed by design. Unsigned builds are fine for
your own Mac; sharing the `.app` with someone else needs the signing and
notarization steps in Phase 4.

If your `searxng` command is a wrapper script that exports
`SEARXNG_SETTINGS_PATH`, that file wins over the one lilchat writes — delete the
export to let lilchat manage the engine list. Public engines still rate-limit or
CAPTCHA at random; lilchat asks six of them and says so in the search note when
a query comes back empty or unrelated.
