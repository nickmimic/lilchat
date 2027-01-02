<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# lilchat 0.3.0

The third release. A small native macOS app for a local, OpenAI-compatible
model — same modes, folders, skills, search and attachments, now with a
Trash that makes deletes safe, whole-document attachments, a context-window
meter and a Migrate chat button for long chats.

## New in 0.3.0

- **Trash.** Deleting a chat, folder or mode asks first and moves it to
  Settings → Trash instead of removing it. Restore anything from there, or
  delete it for good — which warns that it cannot be undone. A mode brings
  back the chats that were deleted with it. The Trash survives restarts and
  nothing is removed until you empty it.
- **Whole-document attachments.** Settings → Chats → **Most document text
  per message** sets how much PDF, Word and text text one message may carry:
  30,000 characters by default, up to 2,000,000. Longer documents are cut at
  a page boundary with a note on the chip; plain-text files are no longer
  refused at 200 KB but read up to 8 MB and cut to the limit.
- **Context window, meter and Migrate chat.** A mode can be given its
  model's **Context window** (tokens); lilchat fills it in by itself when the
  server reports one (vLLM `max_model_len`, LM Studio, llama.cpp `/props`) and
  leaves it blank when the server says nothing (mlx-lm). The line under the
  message box then shows “~3,400 tokens in context · 88% of 5,000”, counting
  Chinese/Japanese at about a token a character. From **85%** a **Migrate
  chat…** button appears: the model writes a one-page summary you can edit
  and confirm, the old chat is filed in a folder named after it (or reused if
  it is already in one; “Title 2” if that name is taken), and **RE: <title>**
  starts in the same folder with that summary and the old chat's
  attachments. A chat already past its window is summarised in passes.

# lilchat 0.2.0

The second release. A small native macOS app for a local, OpenAI-compatible
model: modes with their own settings, folders, skills, honest search, and a
Stop button that stops the model — now with PDF, Word and picture
attachments, vision-language models, one files-or-folders picker, activity
while searching, and new defaults.

## What it does

- **Modes** — each with its own model, token cap, thinking flag, system prompt,
  skills, search toggle and context warning. Three built-ins: Casual, Search,
  and a Getting Started guide that is never sent to a model.
- **Chats and folders** — a chat list per mode, folders that can be reordered,
  renamed, deleted, exported and imported (lilchat's own format or a Claude.ai
  `conversations.json`). Chats inside a folder can be dragged into order or
  moved up and down from their ⋯ menu; the order is kept on the folder and
  travels with exports.
- **Search that says what it read** — SearXNG runs locally, starts on the first
  search, stops after ten minutes idle, prefers authoritative domains, and can
  read the top result's page. When a page blocks the request the note says so
  ("bls.gov blocked the request (HTTP 403) — snippets only") instead of
  pretending there was no text. News-style questions ask for the past month
  first and fall back to everything if that finds nothing; the search context
  opens with today's date, and plain date/time questions are answered without a
  search at all. A "Results look unrelated" warning lives in the note of the
  turn that produced it.
- **Streaming you can stop** — replies stream token by token; **Stop** keeps
  what arrived, marks it, and offers Continue. The server closes the upstream
  connection, so the model stops computing.
- **Search shows it is working** — the chat shows the bouncing dots the moment
  Send is pressed, with the current step beside them (“Searching…”,
  “Reading bbc.com…”, mirrored from the composer status); it used to stay empty
  until the model started writing.
- **New defaults** — *Tell the model its length limit* and *Tell the model today's
  date* are on for new modes and switched on once for existing ones (a mode
  can still turn either off). *This model can see images* is ticked
  automatically when the model's name says it is a vision model or the model
  server reports it; the mode editor says which, and a non-vision mode that
  gets a picture explains how to enable it rather than failing silently.
- **One picker** — **+ → Files or folders…** opens one macOS panel that takes
  files, folders, or both at once (⌘-click). Folders come back as a checklist;
  a browser client, which cannot pick both, keeps the two entries.
- **Attachments** — text files, folders, **PDFs, Word files and pictures** from
  the macOS picker (or the browser's file input on a LAN client).
  - PDFs: text and page markers, tables as Markdown, a note where a picture was
    left out; scanned PDFs are read with Apple's Vision OCR — straight away
    under 10 pages behind a blocking progress bar, after asking (with a time
    estimate) above that.
  - Word: `.docx` keeps headings, lists, bold/italic, links and tables; old
    `.doc` is converted to plain text and says so.
  - Pictures: PNG, JPEG, WebP, GIF, BMP, TIFF, and the pictures inside a PDF
    or a Word file, are sent to vision-language models as image parts — only
    for modes with *This model can see images* ticked (pre-ticked for names
    like Qwen-VL, LLaVA, Gemma 3, GPT-4o, Claude). With vision on they go
    along on their own when the document is attached; the chip's `img` button
    takes them back out, and the file's text says they are attached. Claude
    gets base64 image blocks, the rest image URLs.
  - Chips show their whole name and tags — a long name wraps onto a second
    line instead of being cut off with an ellipsis.
  - The text is stored with the message and re-sent on every later turn in that
    chat, so "what does it say?" then "how many times does it say test?" works.
    A chip's ✕ takes a file or picture out of future requests; the chat keeps
    it, and the flag is saved. A `1:` toggle on each pending chip numbers every
    line so the model can answer "what is line 2?".
- **Light** — one HTML file, no framework, no build step, no polling. Idle CPU
  sits at zero.
- **Local network** — optional: other devices on your network can use the same
  chat UI, without seeing the Mac's files or API keys.

## First-run fixes in this build

- The Getting Started guide is on screen at the first launch, with no click.
- A mode with no model says so instead of showing the first detected model as
  if it were chosen: one detected model is saved automatically, several offer a
  picker in the banner itself, and an unreachable model server says so.
- Trackpad scrolling works everywhere again (the busy overlay used to leave a
  window-level wheel blocker behind after the first save or import). Settings →
  About → Scroll diagnostics records ten seconds of wheel events to the app log.
- "Tell the model today's date" is a per-mode option for modes without search.

## Install

Download `lilchat-0.3.0-arm64.dmg`, open it, drag **lilchat** to Applications.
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
