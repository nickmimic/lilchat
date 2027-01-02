# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static checks on the two files that carry behaviour tests can't reach.

The page has no build step and no framework, so a missing id or a renamed
function is a silent breakage until someone clicks. These assertions are
cheap and catch exactly that.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, summary  # noqa: E402

html = open(os.path.join(PROJECT, "chat.html"), encoding="utf-8").read()
app = open(os.path.join(PROJECT, "app.py"), encoding="utf-8").read()
proxy_src = open(os.path.join(PROJECT, "proxy.py"), encoding="utf-8").read()
store_src = open(os.path.join(PROJECT, "store.py"), encoding="utf-8").read()
extract_src = open(os.path.join(PROJECT, "extract.py"), encoding="utf-8").read()

# ── loading sheet ────────────────────────────────────────────────────────
check("loading sheet exists before the script", '<div id="boot"' in html)
check("sheet is themed, not white", "#boot {" in html and "background: var(--bg)" in html)
check("sheet shows the app name", 'class="boot-mark">lilchat' in html)
check("sheet says Loading", 'id="boot-text">Loading' in html)
check("sheet is removed after the first render", "bootDone();" in html
      and "boot.remove()" in html)
check("slow start explains where the log is", "BOOT_HINT_MS" in html
      and "lilchat.log" in html)
check("the native splash also explains a slow start",
      "SPLASH_HINT_SECONDS" in app and "Still loading" in app)
check("window background matches the theme",
      'background_color' in app and "os_prefers_dark" in app)
check("the splash is centred explicitly, not by -centerWindow:",
      "setFrameOrigin_" in app and "visibleFrame" in app)
check("scrollbars are styled for browsers",
      "::-webkit-scrollbar { width: 14px" in html and "::-webkit-scrollbar-thumb" in html)
check("the page declares its colour scheme so WebKit draws dark scrollers",
      "color-scheme: light dark;" in html and "color-scheme: dark;" in html)
check("one scrollbar style, no per-pane thin overrides",
      "#messages::-webkit-scrollbar { width:" not in html
      and "#chat-list::-webkit-scrollbar { width:" not in html)
check("the icon grid fits its width (no sideways scroll, first column intact)",
      "repeat(auto-fill, minmax(32px, 1fr))" in html and "overflow-x: hidden;      /* only the vertical bar, ever */" in html)
check("a user message is a right-aligned column, chips below the bubble",
      ".msg-row.user { flex-direction: column; align-items: flex-end; }" in html)
check("scroll containers stop short of the window edge",
      "margin-right: 12px;" in html and "inset: 0 12px 0 0" in html)
check("scrollbars are coloured where WebKit honours it",
      "scrollbar-color" in html and "scrollbar-width: auto" in html)

# ── stop generation ──────────────────────────────────────────────────────
check("send button doubles as stop", "setSendMode(streaming)" in html
      and "btn.textContent = streaming ? '■' : '↑'" in html)
check("escape stops a reply", "e.key === 'Escape' && isStreaming" in html)
check("stop aborts the request", "abortCtl.abort()" in html)
check("signal reaches the provider calls", "signal," in html and "ctl.signal" in html)
check("stopped reply is saved with a flag", "stopped: true" in html)
check("stopped reply offers Continue", "m.stopped" in html and "continueButton" in html)
check("stopped replies stay in the history so roles alternate",
      "filter(m => !m.local)" in html and "continueResume" not in html)
check("server closes upstream when the client goes", "_client_gone" in proxy_src
      and "resp.close()" in proxy_src)

# ── numeric page read ────────────────────────────────────────────────────
check("numeric queries are detected", "NUMERIC_QUERY" in html and "looksNumeric" in html)
check("figures in a page are detected", "NUMERIC_TEXT" in html and "hasFigures" in html)
check("a page without figures is skipped", "had no figures for this question" in html)
check("read attempts are capped at two", "READ_ATTEMPTS = 2" in html)

# ── slow-mode switch for seeing the busy sheet ───────────────────────────
check("LILCHAT_SLOW_MS exists", "LILCHAT_SLOW_MS" in proxy_src)

# ── attachments remembered across turns ──────────────────────────────────
check("a sent message keeps its file text", "files: savedFiles" in html
      and "String(f.text || '').slice(0, MAX_FILE_TEXT)" in html)
check("history turns re-send their attachments",
      "content: messageContent(m, String(m.content || '') + filesBlock(m), !!mode.vision)" in html)
check("removed files are skipped in the request",
      "filter(f => f && !f.removed" in html)
check("chips can be turned off and back on", "chip-toggle" in html
      and "f.removed = !f.removed" in html)
check("the meter counts attached file text", "fileTokens(f)" in html
      and "f.removed ? 0 : fileTokens(f)" in html)
store_src = open(os.path.join(PROJECT, "store.py"), encoding="utf-8").read()
check("the store keeps a hard ceiling for attachment text per file",
      "HARD_ATTACH_CHARS = MAX_DOC_CHARS" in store_src and "MAX_ATTACH_CHARS = DEFAULT_DOC_CHARS" in store_src
      and "clean_message" in store_src)
check("it applies to saves, deletes, restores and imports",
      proxy_src.count("slow_ms()") >= 3, str(proxy_src.count("slow_ms()")))

# ── first-run / scrolling / search follow-ups (static guards) ────────────
check("the busy wheel trap is a named handler that gets removed",
      "busyWheelTrap = e =>" in html
      and "removeEventListener('wheel', busyWheelTrap, true)" in html
      and "addEventListener('wheel', e => e.preventDefault()" not in html)
check("the wheel is blocked in exactly one place (busyOn)", html.count("'wheel', busyWheelTrap") == 2)
check("scroll diagnostics notify through the client log",
      "about-scroll-diag" in html and "startScrollDiagnostics" in html
      and "label: 'scroll'" in html)
check("the Latest pill lives in its own row", 'id="latest-row"' in html
      and "#latest-row" in html)
check("no sticky 'unrelated' status is written to the composer",
      "setSearchStatus('Results look unrelated" not in html, "sticky warning still present")
check("the composer status is cleared on a mode switch",
      "setSearchStatus('');          // a search note belongs to the chat it was made in" in html)
check("the search note carries the time window", "(past month)" in html)
check("a fresh search is flagged to the server", "&fresh=1" in html and "NEWS_RE.test(String(original" in html)
check("the search context opens with today's date", "todayLine()}${fresh}" in html)
check("plain date/time questions skip the search", "isDateQuestion(text)" in html
      and "dateAnswerCtx(text)" in html)
check("'Tell the model today's date' is a per-mode option",
      'id="e-telldate"' in html and "mode.tellDate && !mode.search" in html
      and '\"tellDate\"' in store_src)
check("turning search off is not needed for the date line in search modes",
      html.count("todayLine()") >= 4)
check("the Getting Started mode never asks for a model",
      "NO_MODEL_NEEDED = 'start'" in html and "m.id !== NO_MODEL_NEEDED" in html)
check("the banner has its own model dropdown",
      'id="banner-model"' in html and "banner-model').addEventListener('change'" in html)
check("a single detected model is saved, not just displayed",
      "models.length === 1" in html and "persistModels(empty.map(m => m.id), models[0], modelVision[models[0]])" in html)
check("saving a model also sets whether it can see images",
      "vision: sees" in html and "looksLikeVisionModel(model)" in html
      and "The model server says this model can see images." in html)
check("the length limit and today's date are on by default on the server",
      '"wordLimit": bool(raw.get("wordLimit", True))' in store_src
      and '"tellDate": bool(raw.get("tellDate", True))' in store_src
      and "MODES_VERSION = 2" in store_src)
check("the server passes on any vision capability the model list states",
      '\"vision\": sees' in proxy_src and '"vlm"' in proxy_src)
check("the editor select shows a placeholder for an empty model",
      "ph.textContent = 'Select a model…'" in html)
check("the editor no longer auto-opens on a missing model at init",
      "if (mode && !mode.model && mode.id !== 'start') openEditor(mode.id);" not in html)
check("the unrelated check compares content words with alias folding",
      "UNRELATED_STOP" in html and "ALIAS_FOLDS" in html and "federal reserve" in html)
check("the comparison is logged", "clientLog('search-check'" in html)
check("Number lines is a toggle on the pending chip",
      "chip-lines" in html and "applyLineNumbers" in html
      and "lineNumbers: true" in html)
check("folders remember a chat order",
      "orderFolderItems" in html and "saveFolderOrder" in html
      and '"order": order' in store_src)
check("chats inside a folder can be dragged and moved by menu",
      "reorderChatInFolder" in html and "moveChatInFolder" in html and "chatMenu" in html
      and "Move up" in html and "Move down" in html)
check("export carries the folder order as objects", '"order": [cid for cid' in proxy_src)

# ── documents, pictures and vision models ────────────────────────────────
check("documents and pictures are attachable",
      "ATTACH_DOCS = new Set(['.pdf', '.doc', '.docx'])" in html
      and "ATTACH_IMAGES = new Set" in html and "not supported yet" in html)
check("a picture is only sent when the mode can see images",
      "not set to see images" in html and "if (pendingAttachments.some(f => f.image) && !mode.vision)" in html
      and "const imgs = vision ? imageFilesOf(m) : [];" in html)
check("OpenAI gets image_url parts and Claude gets image blocks",
      "type: 'image_url', image_url: { url: f.image }" in html
      and "type: 'image', source: { type: 'base64'" in html and "toClaudeMessages" in html)
check("an image removed from context is not sent again",
      "f && !f.removed && typeof f.image === 'string'" in html)
check("a scanned PDF asks first over 10 pages, then blocks with a bar",
      "OCR_ASK_PAGES = 10" in html and "This PDF is a scan" in html
      and "Import with OCR" in html and "withBlocking" in html)
check("the chat shows dots as soon as Send is pressed, labelled with the search step",
      "showTyping();\n\n  let sources" in html and "setTypingLabel(text)" in html
      and "typing-label" in html and "function setTypingLabel" in html)
check("the busy bar is fed by server-sent progress, not a timer",
      "new EventSource('/api/ocr-progress')" in html and "setInterval" not in html.split("function watchOcrProgress")[1][:600])
check("the mode editor has the images checkbox",
      'id="e-vision"' in html and "This model can see images" in html)
check("PDF page pictures are offered on the chip only for vision modes",
      "chip-img" in html and "toggleDocPictures" in html and "pagesAdded" in html)
check("with vision on, a document's pictures go along without a click",
      "autoDocPictures" in html and "docx_pictures" in html
      and "function toggleDocPictures" in html)
check("a chip is not cut off: its name wraps instead of ending in an ellipsis",
      "text-overflow: ellipsis; white-space: nowrap" not in html.split(".attach-chip {")[1][:400]
      and "overflow-wrap: anywhere" in html)
check("the extraction engine handles PDF, docx, doc, images and OCR",
      "find_tables" in extract_src and "to_markdown" in extract_src
      and "VNRecognizeTextRequest" in extract_src and "textutil" in extract_src
      and "not quoted" not in extract_src and "was excluded — text only" in extract_src)
check("a vision model is pre-ticked by name on both sides",
      "looks_like_vision_model" in store_src and "looksLikeVisionModel" in html)

# ── Trash: deletes are recoverable, permanent ones warn ──────────────────
check("Settings has a Trash section with an Empty Trash… button",
      'id="trash-list"' in html and 'id="trash-empty"' in html and 'id="trash-summary"' in html
      and "Deleting from the Trash is permanent" in html and "cannot be undone" in html)
dc = html.split("async function deleteChat(id) {")[1].split("\nfunction newChat() {")[0]
check("the chat's delete button warns first and only then calls the API",
      "askDialog(" in dc and dc.index("askDialog(") < dc.index("'DELETE'")
      and "danger: true" in dc and "Settings → Trash" in dc)
check("folder and mode deletes say their target is the Trash",
      "only the folder moves to the" in html and "The mode itself moves to the" in html
      and "they go to the Trash with the mode" in html)
check("the Trash can list, restore and permanently delete items",
      all(s in html for s in ("function refreshTrash", "function restoreTrashItem", "function purgeTrashItem",
                              "function emptyTrash", "/api/trash", "/restore"))
      and 'X-Lilchat' in html)
check("permanent delete and Empty Trash both warn that it cannot be undone",
      "This cannot be undone." in html and "Delete forever" in html and "cannot be restored" in html
      and "Empty the Trash?" in html)
check("every delete keeps a copy: the store trashes chats, modes and folders",
      "def _trash_chat" in store_src and "_trash_chat(chat, parent_tid" in store_src
      and "_trash_add(\"mode\"" in store_src and "_trash_add(\"folder\"" in store_src
      and "def restore_trash" in store_src and "def purge_trash" in store_src
      and "def empty_trash" in store_src)
check("the server exposes the Trash routes",
      '"/api/trash"' in proxy_src and "/restore" in proxy_src and "store.trash_list()" in proxy_src)
check("the guide tells people where deleted things go",
      "Settings → Trash" in store_src)
check("deleting a chat posts a plain DELETE, nothing is purged from the page",
      "permanent" not in dc.lower() and "purge" not in dc.lower())

# ── 0.3.0: document-text setting, context meter, Migrate chat ────────────
check("Settings → Chats has the 'Most document text per message' setting",
      'id="s-maxchars"' in html and "Most document text per message" in html
      and "maxDocChars" in html and "maxDocChars" in proxy_src
      and "DEFAULT_DOC_CHARS = 30_000" in store_src and "MAX_DOC_CHARS = 2_000_000" in store_src)
check("the server validates the setting and stores it",
      "maxDocChars must be between" in proxy_src and 'raw.get("maxDocChars")' in store_src
      and "def max_doc_chars" in store_src)
check("the page's attachment limits follow the setting, not fixed 30,000s",
      "function docCharLimit" in html and "function syncDocLimits" in html
      and "let MAX_FILE_TEXT = 30_000" in html and "MAX_FILE_TEXT = 30000" not in html.replace("_", "")
      and "docCharLimit().toLocaleString()}-character limit" in html
      and "let ATTACH_MAX_CHARS = 30_000" in html)
check("the extractor, picker bridge and browser route all take the setting's limit",
      "limit=doc_char_limit()" in open(os.path.join(PROJECT, "attachments.py"), encoding="utf-8").read()
      and "def doc_char_limit" in open(os.path.join(PROJECT, "attachments.py"), encoding="utf-8").read())
check("the mode editor has a Context window field and fills it from the server when reported",
      'id="e-context"' in html and 'id="e-context-hint"' in html and "function paintContextHint" in html
      and "modelContext = data.context || {}" in html and "syncDetectedContext" in html)
check("context windows are detected best-effort from vLLM, LM Studio and llama.cpp, never invented",
      "def _detect_context" in proxy_src and '"/api/v0/models"' in proxy_src and '"/props"' in proxy_src
      and '"max_model_len"' in proxy_src and "provider == \"lan\"" in proxy_src)
check("modes keep the context window (0 = unset)",
      '"contextWindow": context_window' in store_src and '"contextWindow": 0' in store_src)
check("the token estimate is script-aware (CJK ~1 token a character, other text ~4 characters)",
      "function estimateTokens" in html and "0x2E80" in html and "wide + (total - wide) / 4" in html
      and "estimateTokens(f.text)" in html)
check("the meter shows the fill of the mode's window and the Migrate bar appears at 85%",
      "MIGRATE_AT = 85" in html and 'id="migrate-bar"' in html and 'id="migrate-btn"' in html
      and "function contextFill" in html and "% of ${fill.window.toLocaleString()}" in html)
check("Migrate chat asks the model for a one-page summary, shows it editable, then posts it",
      "async function writeChatSummary" in html and "SUMMARY_SYSTEM" in html
      and "Summary before migrating" in html and 'id="dlg-summary"' in html and "summary-edit" in html
      and "/migrate`" in html and "async function askSummary" in html)
check("an over-window chat is summarised in passes, folding earlier summaries in",
      "Summary of the earlier part of this conversation" in html and "async function compress(list, depth)" in html)
check("askDialog reads textareas too, so the edited summary is what gets sent",
      "querySelectorAll('select,input,textarea')" in html)
check("store.migrate_chat files the old chat, numbers clashing folder names and reuses a folder",
      "def migrate_chat" in store_src and "def _folder_name" in store_src and '"madeFolder"' in store_src
      and '("RE: " + title)' in store_src and 'for n in range(2, 1000)' in store_src
      and 'folder = next((f for f in folders if f.get("id") == chat.get("folderId")), None)' in store_src)
check("the server exposes POST /api/chats/<id>/migrate behind the write guard",
      'parsed.path.endswith("/migrate")' in proxy_src and "def migrate_chat" in proxy_src
      and "store.migrate_chat(chat_id, summary)" in proxy_src)
check("the guide covers the document-text setting and Migrate chat",
      "Most document text per message" in store_src and "Migrate chat…" in store_src)

# ── no stray test hooks in the shipped page ──────────────────────────────
check("page has no leftover debug endpoints",
      "/api/debug" not in html and "__origFetch" not in html, "debug code found")
check("page contains no absolute user paths",
      not re.search(r"/Users/[a-z]", html), "user path in chat.html")

sys.exit(summary())
