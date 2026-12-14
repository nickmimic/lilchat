<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# lilchat 0.1.0

The first release. A small native macOS app for a local, OpenAI-compatible
model: modes with their own settings, folders, skills, honest search, and a
Stop button that stops the model.

## What it does

- **Modes** — each with its own model, token cap, thinking flag, system prompt,
  skills, search toggle and context warning. Three built-ins: Casual, Search,
  and a Getting Started guide that is never sent to a model.
- **Chats and folders** — a chat list per mode, folders that can be reordered,
  rename, delete, export and import (lilchat's own format or a Claude.ai
  `conversations.json`).
- **Search that says what it read** — SearXNG runs locally, starts on the first
  search, stops after ten minutes idle, prefers authoritative domains, and can
  read the top result's page. When a page blocks the request the note says so
  ("bls.gov blocked the request (HTTP 403) — snippets only") instead of
  pretending there was no text.
- **Streaming you can stop** — replies stream token by token; **Stop** keeps
  what arrived, marks it, and offers Continue. The server closes the upstream
  connection, so the model stops computing.
- **Attachments** — text files and folders from the macOS picker. The text is
  stored with the message and re-sent on every later turn in that chat, so
  "what does it say?" then "how many times does it say test?" works. A chip's ✕
  takes a file out of future requests; the chat keeps the text.
- **Light** — one HTML file, no framework, no build step, no polling. Idle CPU
  sits at zero.
- **Local network** — optional: other devices on your network can use the same
  chat UI, without seeing the Mac's files or API keys.

## Install

Download `lilchat-0.1.0-arm64.dmg`, open it, drag **lilchat** to Applications.
See the README for the first-launch steps on macOS and for pointing it at your
model.

## Requirements

- Apple Silicon Mac (arm64), macOS 11 or later.
- A model server that speaks the OpenAI chat-completions API. lilchat ships no
  model.

## Licence

lilchat is free software under the GNU AGPL-3.0-or-later. SearXNG, bundled as
the search engine, is AGPL-3.0-or-later as well and is used unmodified.
Source: https://github.com/nickmimic/lilchat — third-party licences are in
`THIRD_PARTY_NOTICES.txt` (also inside the app, Settings → About).

## Checksums

The `.sha256` next to the disk image has the SHA-256 of the download.
