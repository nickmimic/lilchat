# lilchat

A small chat app for your local LLM, for Apple Silicon Macs. It has modes (each with its own model, system prompt and skills), built-in web search, and file attachments.

The UI is one HTML file, and the server is Python's standard library plus pywebview for the window. No npm, no bundler, no CDN scripts, and nothing is added to the model's context that you didn't configure.

![lilchat with web search](docs/images/search.png)

## Download

**[Latest release](https://github.com/nickmimic/lilchat/releases/latest)**, or the file directly: [lilchat-0.3.0-arm64.dmg](https://github.com/nickmimic/lilchat/releases/download/v0.3.0/lilchat-0.3.0-arm64.dmg)

- Requires Apple Silicon (arm64) and macOS 11 or later. There is no Intel build.
- Open source under AGPL-3.0-or-later. Search is bundled (SearXNG, also AGPL-3.0-or-later).

## Install

1. Open the `.dmg` and drag **lilchat** onto the Applications shortcut.

2. The app is not notarized by Apple, so macOS blocks the first launch. Try to open it once and dismiss the warning. Then open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** for lilchat. The terminal equivalent:

   ```
   xattr -d com.apple.quarantine /Applications/lilchat.app
   open /Applications/lilchat.app
   ```

3. On first launch macOS may ask whether lilchat can find devices on your local network. Allow it if you want other devices on your Wi-Fi to use lilchat. If you only use it on this Mac, you can deny it. Search and your model still work.

4. Point lilchat at your model. Start any OpenAI-compatible server (mlx-lm, llama.cpp, LM Studio, Ollama), then open **Settings** and set the LLM server URL:

   - Model on the same Mac: `http://127.0.0.1:8086` (use the port your server prints; Ollama's OpenAI endpoint is `http://127.0.0.1:11434`)
   - Model on another machine: `http://<that-machine's-ip>:8086`, started with `--host 0.0.0.0` (or its equivalent) so it answers other devices

   Then click **Edit** next to a mode's name and pick a model from the list.

5. Search works out of the box. lilchat ships SearXNG, starts it on your first search, and stops it after ten minutes without one.

## What it does

![Mode editor](docs/images/mode-settings.png)

- **Modes.** The sidebar on the left lists modes. Each mode has its own provider, model, system prompt, skill files, max tokens, thinking on or off, and search on or off. Built in: **Casual**, **Search**, and **Getting Started**, a short guided tour. Click **+ Add** to make your own. Pick an icon from 50 built-in line icons or use an emoji.
- **Chats and folders.** The second sidebar lists the chats of the current mode. Group them in folders and drag them to reorder.
- **Web search.** Shows the cleaned query and the result titles above each answer. Official sources are preferred, and a mode can also read the top page for figures. If a page is blocked, the note tells you why.
- **Attachments.** The **+** button opens the macOS file picker, for files or a folder. Nothing is sent until you press Send. Text and code files, **PDF** (text; tables become Markdown; each page is marked), **Word** (`.docx`: headings, lists, bold/italic, tables, links; old `.doc` as plain text) and **pictures** (PNG, JPEG, WebP, GIF, BMP, TIFF; shrunk to 1280 px). A PDF with no text layer is offered for **OCR** with Apple's Vision (about a second a page; it asks first above 10 pages, and the window is blocked while it reads). Pictures printed in a PDF (or embedded in a Word file) are noted as left out of the text; for a **vision-language model** (Qwen-VL, LLaVA, Gemma 3, GPT-4o…) the pictures are attached to the message as images automatically — *This model can see images* in the mode editor is ticked for a model whose name says it is a vision model, or when the model server reports it, and the editor says which of the two it went on; the chip's `img` button takes them back out, and the text of the file says they are attached. The file text stays in the chat, so follow-up questions still work, and you can remove a file from later requests with its ✕.
- **Skills.** Attach `.md` or `.txt` files to a mode. The text is added to that mode's system prompt, with a token estimate and a warning when it gets large.
- **Stop and Continue.** Stop (or Escape) halts the reply and tells the server to close the connection to your model. A truncated or stopped reply has a **Continue** button.
- **Claude and OpenAI (optional).** Add an API key in Settings and pick that provider per mode. Keys stay on the server and are never sent to the page.
- **Trash.** Deleting a chat, a folder or a mode asks first and only moves it to **Settings → Trash**; nothing is removed until you press **Delete forever** or **Empty Trash…** there, which warns that it cannot be undone. Restoring a mode brings back the chats that were deleted with it.
- **Long documents and the context window.** **Settings → Chats → Most document text per message** sets how much PDF, Word and text one message may carry (30,000 characters by default, up to 2,000,000; longer documents are cut at a page boundary with a note on the chip). Give a mode its model's **Context window** (the editor fills it in when the server reports one; mlx-lm and mlx_vlm do not, so type the number you started it with — see *Model servers, especially MLX* below) and the line under the message box shows the estimated fill, e.g. “~3,400 tokens in context · 88% of 5,000”. From **85%** a **Migrate chat…** button appears: the model writes a one-page summary to edit and confirm, the old chat is filed in a folder named after it, and **RE: <title>** starts in that folder with the summary and the old chat's attachments.
- **Chats in and out.** Export uses a Save dialog. Import accepts a lilchat export or a Claude.ai `conversations.json`, and asks which mode to file the chats under.

## Where things are stored

```
~/Library/Application Support/lilchat/   settings, modes, chats, search settings
~/Library/Logs/lilchat/lilchat.log       what the app did
```

To uninstall, quit lilchat, move `lilchat.app` to the Bin, and delete those two folders. Nothing else is installed.

## Using it from another device

lilchat can serve its UI on your network at `http://<mac-ip>:8889/`. This is on by default and can be switched off in Settings (restart to apply). Other devices can use the app, but they cannot read or change your API keys or read files on your Mac.

## Model servers, especially MLX (mlx-lm / mlx_vlm)

lilchat talks to any OpenAI-compatible chat-completions server. A few things are worth knowing when the model runs on Apple Silicon with MLX:

- **Context window.** mlx-lm and mlx_vlm do not report their context length (`/v1/models` carries only the id and a few flags), so lilchat cannot fill in *Context window* in the mode editor by itself — type it in, or leave it blank. The model's trained window is in its `config.json`: `max_position_embeddings`, under `text_config` for vision-language models (Qwen4-35B-A3B says `1048576`). That is the ceiling, not a recommendation: a 35B model in 4-bit gets slower and less precise long before it. A smaller figure you are happy to stay under (128k, say) makes the fill meter and the 85% Migrate chat button arrive at a useful size; the real window makes the percentage literal and Migrate practically never shows.
- **Long prefill timeout in `mlx_vlm.server`.** The server gives up if the first token takes longer than 600 seconds to arrive. Prefill runs at roughly 400 tokens a second on an M-series Mac for a 4-bit 35B model, so prompts past ~240,000 tokens (a whole book) can fail with `Timed out waiting for 600s for the next generated token` even though the model fits them. Raise the server's limit in the script that launches it, before the `python` line:

  ```bash
  export MLX_VLM_TOKEN_QUEUE_TIMEOUT=3600   # seconds; 600 by default
  python -m mlx_vlm.server --model … --host 0.0.0.0 --port 8086
  ```

  Screenplays, papers and other documents of a few dozen thousand tokens prefill in a minute or two and never meet this limit. Ollama, llama.cpp's server, vLLM and LM Studio do not have this per-request first-token timer.
- **Fill percentages are estimates.** lilchat counts about four characters to a token for Latin text and one token per character for Chinese and Japanese; dense text full of citations and numbers tokenizes finer, so the real prompt can be 15–20% larger than the number under the message box. Leave room.

## Limits

- Apple Silicon only. Port 8889 is fixed. The app is about 190 MB: PyMuPDF (the PDF reader) is the largest part of it.
- Word `.xlsx`, `.pptx`, `.rtf`, `.odt` and HEIC pictures are not read (they are listed as skipped). Whether a model can see images is judged from its name or from what the model server reports; lilchat never probes the model itself, so a model with an unusual name may need *This model can see images* ticked by hand.
- Scanned pages are read in English and the other languages Vision knows, as text only: tables inside a scan come out as lines, not as a table.
- The build is not notarized, so expect the first-launch steps above.
- Search depends on public search engines, which sometimes block or rate-limit. When a search fails or looks unrelated, the note under your message says so.
- Small local models make mistakes with line counts and long documents, so check anything important.

## Build from source

```
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python pywebview pyinstaller pymupdf pyobjc-framework-Vision

./build_searxng.sh     # once: freezes the bundled search engine
./build_app.sh         # runs the tests, builds and signs (ad-hoc), smoke-tests
open dist/lilchat.app
```

`./release.sh` builds the `.dmg` and checksum. To run it in a browser for development, use `./start.command`. To run the tests, use `./run_tests.sh`.

For a build that macOS accepts without a warning, you need a paid Apple Developer account. Set `SIGN_IDENTITY` and `NOTARY_PROFILE` in the environment before running `./build_app.sh`.

## License

lilchat is free software under the **GNU Affero General Public License, version 3 or later**. Copyright (C) 2026 nickmimic. See [LICENSE](LICENSE). Third-party licenses, including SearXNG's, are in [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).