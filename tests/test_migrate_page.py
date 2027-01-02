# SPDX-License-Identifier: AGPL-3.0-or-later
"""The context meter and the Migrate chat button, in the real WKWebView.

A stub model server answers the summary request and records what was sent.
The page must: hide the button on a short chat, show it from 85% with the
percentage, warn before migrating, let the summary be edited, and on Migrate
open "RE: <title>" in a folder with the summary and the attachments.
"""
import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8910
STUB_PORT = 9920
DATA = fresh_data("lilchat-migrate-page")

import store  # noqa: E402

REQS = []
SUMMARY = "The user shared a long story and we discussed its opening scene and characters."


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/__stub"):
            return self._json({"count": len(REQS), "last": REQS[-1] if REQS else None})
        return self._json({"object": "list", "data": [{"id": "stub", "object": "model"}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        REQS.append(body)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for chunk in (SUMMARY[:40], SUMMARY[40:]):
                evt = {"choices": [{"delta": {"content": chunk}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.02)
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"completion_tokens":16}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
stub.daemon_threads = True
threading.Thread(target=stub.serve_forever, daemon=True).start()

# ── seed: two chats in a mode with a 5,000-token window, one over its window
store.ensure_layout()
s = store.load_settings()
s["llmBaseUrl"] = f"http://127.0.0.1:{STUB_PORT}"
s["ui"]["lastMode"] = "casual"
s["ui"]["lastChat"] = "longchat"
store.save_settings(s)

modes = store.load_modes()
for m in modes:
    if m["id"] == "casual":
        m.update(model="stub", contextWindow=5000, maxTokens=1024, tellDate=False,
                 wordLimit=False, systemPrompt="", skills=[], search=False, vision=False)
over = dict(next(m for m in modes if m["id"] == "casual"))
over.update(id="overmode", name="Over mode", contextWindow=2000, maxTokens=600)
modes.append(over)
store.save_modes(modes)

# The window is 5,000 tokens with a 1,024-token reply reserved. The file is
# small (~585 tokens); the conversation fills the rest, so migrating — which
# keeps the file — brings the fill back down well under 85%.
STORY = "Once upon a time. " * 130           # 2,340 chars ≈ 585 tokens
store.put_chat({"id": "longchat", "modeId": "casual", "title": "Long story", "messages": [
    {"role": "user", "content": "Look at this story please.", "files": [{"name": "story.txt", "text": STORY}]},
    {"role": "assistant", "content": "It is a story about something. " * 85},
    {"role": "user", "content": "What happens next in the story? " * 150},
    {"role": "assistant", "content": "The door is orange and the hero waits. " * 100}]})
store.put_chat({"id": "shortchat", "modeId": "casual", "title": "Short", "messages": [
    {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]})
store.put_chat({"id": "overchat", "modeId": "overmode", "title": "Over", "messages": [
    {"role": "user", "content": "x" * 3000},
    {"role": "assistant", "content": "y" * 2000},
    {"role": "user", "content": "z" * 2000}]})

server = start_server(PORT)

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = {};
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 12000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(50); }
    return false;
  };
  const q = s => document.querySelector(s);
  const qa = s => [...document.querySelectorAll(s)];
  const dlgBtn = label => qa('#dialog-actions button').find(b => b.textContent.trim() === label);
  const stubInfo = async () => (await (await fetch('http://127.0.0.1:9920/__stub')).json());
  const jget = async path => (await fetch(path)).json();
  const stage = s => { result.stage = s; };

  await waitFor(() => q('#context-meter') && q('#context-meter').textContent.includes('% of 5,000'));
  await wait(200);
  result.initial = {
    meter: q('#context-meter').textContent,
    cls: q('#context-meter').className,
    barHidden: q('#migrate-bar').hidden,
    barText: q('#migrate-text').textContent,
    btn: q('#migrate-btn').textContent.trim(),
    active: activeChatId,
  };

  // ── a short chat: no button
  await openChat('shortchat');
  await waitFor(() => q('#context-meter').textContent.includes('% of 5,000') && q('#migrate-bar').hidden);
  await wait(200);
  result.short = { meter: q('#context-meter').textContent, barHidden: q('#migrate-bar').hidden };

  // ── the long chat again: button comes back
  await openChat('longchat');
  await waitFor(() => !q('#migrate-bar').hidden);
  result.back = { barHidden: q('#migrate-bar').hidden, barText: q('#migrate-text').textContent };

  // ── 1. first click → summary dialog → Cancel changes nothing
  stage('click1');
  q('#migrate-btn').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open') && q('#dlg-summary'));
  result.dialog = {
    title: q('#dialog-title').textContent,
    body: q('#dialog-body').textContent,
    buttons: qa('#dialog-actions button').map(b => b.textContent.trim()),
    summary: q('#dlg-summary').value,
    textarea: !!q('textarea.summary-edit'),
  };
  stage('cancel1');
  dlgBtn('Cancel').click();
  await waitFor(() => !q('#dialog-overlay').classList.contains('open'));
  stage('cancel1b');
  await waitFor(() => !migrateBusy && q('#migrate-btn').textContent.trim() === 'Migrate chat…');
  stage('cancel1c');
  await wait(250);
  const mods1 = await jget('/api/modes');
  result.cancel = {
    active: activeChatId,
    folders: (mods1.modes.find(m => m.id === 'casual') || {}).folders || [],
    requests: (await stubInfo()).count,
    barHidden: q('#migrate-bar').hidden,
  };

  // ── 2. again, edit the summary, Migrate
  q('#migrate-btn').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open') && q('#dlg-summary'));
  const ta = q('#dlg-summary');
  ta.value = ta.value + '\nEDITED BY USER: keep the orange door.';
  dlgBtn('Migrate chat').click();
  await waitFor(() => activeChatId && activeChatId !== 'longchat' && chats[activeChatId]
                      && chats[activeChatId].title === 'RE: Long story');
  await waitFor(() => q('#context-meter').textContent.includes('% of 5,000'));
  await wait(300);
  const newId = activeChatId;
  const mods2 = await jget('/api/modes');
  const casual = mods2.modes.find(m => m.id === 'casual') || {};
  const oldChat = await jget('/api/chats/longchat');
  const newChat = await jget('/api/chats/' + encodeURIComponent(newId));
  const info = await stubInfo();
  result.migrated = {
    newId,
    newTitle: chats[newId].title,
    msgText: q('#messages').textContent,
    chips: qa('#messages .attach-chip').map(c => c.textContent.trim()),
    meter: q('#context-meter').textContent,
    barHidden: q('#migrate-bar').hidden,
    folders: (casual.folders || []).map(f => ({ name: f.name, order: f.order })),
    oldFolder: oldChat.folderId,
    newFolder: newChat.folderId,
    newMsgCount: (newChat.messages || []).length,
    newMsgRole: ((newChat.messages || [])[0] || {}).role,
    newMsgSummaryOf: ((newChat.messages || [])[0] || {}).summaryOf,
    newMsgFiles: (((newChat.messages || [])[0] || {}).files || []).map(f => f.name),
    newMsgText: (((newChat.messages || [])[0] || {}).content || ''),
    requests: info.count,
    reqSystem: ((info.last || {}).messages || [])[0] || {},
    reqHasStory: JSON.stringify((info.last || {}).messages || []).includes('Once upon a time.'),
    reqMaxTokens: (info.last || {}).max_tokens,
    folderHeader: qa('.folder-row .folder-name').map(e => e.textContent.trim()),
    folderRows: qa('.chat-item.in-folder').length,
  };

  // ── 3. a chat already past its window: the meter says full, the summary is
  //     written in two passes, and Cancel leaves the mode untouched
  selectMode('overmode');
  await wait(200);
  await openChat('overchat');
  await waitFor(() => q('#context-meter').textContent.includes('% of 2,000'));
  await wait(250);
  const before = (await stubInfo()).count;
  result.over = {
    meter: q('#context-meter').textContent,
    cls: q('#context-meter').className,
    barHidden: q('#migrate-bar').hidden,
    barText: q('#migrate-text').textContent,
    before,
  };
  q('#migrate-btn').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open') && q('#dlg-summary'));
  const info2 = await stubInfo();
  result.overflow = {
    calls: info2.count - before,
    lastHasMarker: JSON.stringify((info2.last || {}).messages || [])
      .includes('[Summary of the earlier part of this conversation]'),
    summary: q('#dlg-summary').value,
  };
  dlgBtn('Cancel').click();
  await waitFor(() => !q('#dialog-overlay').classList.contains('open'));
  await waitFor(() => !migrateBusy);
  await wait(250);
  const mods3 = await jget('/api/modes');
  result.overCancel = {
    active: activeChatId,
    folders: (mods3.modes.find(m => m.id === 'overmode') || {}).folders || [],
  };

  result.done = true;
  } catch (e) {
    result.error = (result.stage || '?') + ' :: ' + String((e && e.message) || e) + ' :: ' + String((e && e.stack) || '');
  }
})();
"""

window = webview.create_window("migrate page test", f"http://127.0.0.1:{PORT}/",
                               width=1000, height=760, hidden=True)


def work():
    time.sleep(4)
    try:
        window.evaluate_js("1")
    except Exception as e:
        print("EVAL FAILED:", e, flush=True)
    window.evaluate_js(SCENARIO)
    deadline = time.time() + 60
    got = None
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            raw = window.evaluate_js("JSON.stringify(window.__result || null)")
        except Exception:
            continue
        if raw and raw != "null":
            got = json.loads(raw)
            if got.get("done") is True or got.get("error"):
                break
    if not got:
        check("migrate page scenario finished", False, "no result from the page")
    else:
        check("migrate page scenario finished", got.get("done") is True, str(got.get("error") or got)[:400])

        init = got.get("initial") or {}
        pct = int("".join(ch for ch in (init.get("meter") or "").split("%")[0].split("·")[-1] if ch.isdigit()) or 0)
        check("the meter shows the chat, the percentage and the window",
              "% of 5,000" in (init.get("meter") or "") and 85 <= pct < 100 and "warn" in (init.get("cls") or ""),
              str(init)[:200])
        check("at ≥85% the Migrate chat… button is shown with the fill",
              init.get("barHidden") is False and "full —" in (init.get("barText") or "")
              and init.get("btn") == "Migrate chat…" and init.get("active") == "longchat", str(init)[:240])

        short = got.get("short") or {}
        check("a short chat shows its fill and hides the button",
              short.get("barHidden") is True and "% of 5,000" in (short.get("meter") or ""), str(short))

        back = got.get("back") or {}
        check("opening the long chat again brings the button back",
              back.get("barHidden") is False and "full —" in (back.get("barText") or ""), str(back))

        dlg = got.get("dialog") or {}
        check("clicking it asks the model and shows the editable one-page summary first",
              dlg.get("title") == "Summary before migrating" and dlg.get("textarea") is True
              and dlg.get("summary") == SUMMARY and "Cancel" in (dlg.get("buttons") or [])
              and "Migrate chat" in (dlg.get("buttons") or []), str(dlg)[:260])
        check("the dialog says the summary and attachments go to 'RE: …' in a folder and the old chat is kept",
              "RE: Long story" in (dlg.get("body") or "") and "folder" in (dlg.get("body") or "")
              and "old chat" in (dlg.get("body") or ""), str(dlg.get("body"))[:200])

        cancel = got.get("cancel") or {}
        check("Cancel changes nothing: same chat, no folder, one summary request",
              cancel.get("active") == "longchat" and cancel.get("folders") == []
              and cancel.get("requests") == 1 and cancel.get("barHidden") is False, str(cancel)[:240])

        mig = got.get("migrated") or {}
        check("Migrate opens 'RE: Long story' in the same mode",
              mig.get("newTitle") == "RE: Long story" and mig.get("newId") != "longchat", str(mig)[:160])
        check("the new chat shows the edited summary",
              "EDITED BY USER: keep the orange door." in (mig.get("msgText") or "")
              and SUMMARY[:30] in (mig.get("msgText") or ""), str(mig.get("msgText"))[:160])
        check("and its attachment chip", any("story.txt" in c for c in (mig.get("chips") or [])),
              str(mig.get("chips")))
        check("a folder named after the chat holds the old chat then the new one",
              mig.get("folders") and mig["folders"][-1]["name"] == "Long story"
              and mig["folders"][-1]["order"][-2:] == ["longchat", mig.get("newId")],
              str(mig.get("folders")))
        check("both chats carry the folder id on the server",
              mig.get("oldFolder") and mig.get("oldFolder") == mig.get("newFolder"),
              f"{mig.get('oldFolder')} / {mig.get('newFolder')}")
        check("the new chat has one user message: the summary, marked as coming from the old chat",
              mig.get("newMsgCount") == 1 and mig.get("newMsgRole") == "user"
              and mig.get("newMsgSummaryOf") == "longchat"
              and mig.get("newMsgFiles") == ["story.txt"]
              and "EDITED BY USER" in (mig.get("newMsgText") or "")
              and "Summary of the previous chat “Long story”" in (mig.get("newMsgText") or ""),
              f"{mig.get('newMsgRole')} {mig.get('newMsgFiles')} {str(mig.get('newMsgText'))[:80]}")
        check("the sidebar shows the folder with both chats inside",
              any("Long story" in h for h in (mig.get("folderHeader") or []))
              and (mig.get("folderRows") or 0) >= 2, str(mig.get("folderHeader")))
        check("after migrating the conversation is gone: the fill drops below 85% and the button hides",
              mig.get("barHidden") is True and "% of 5,000" in (mig.get("meter") or "")
              and int("".join(ch for ch in (mig.get("meter") or "").split("%")[0].split("·")[-1]
                              if ch.isdigit()) or 99) < 85, str(mig.get("meter")))
        check("the summary request sent the story text to the model with the summary instruction",
              mig.get("reqHasStory") is True and "compress a chat" in str(mig.get("reqSystem")),
              str(mig.get("reqSystem"))[:200])
        check("and it asked for a one-page summary (max_tokens from the mode)",
              mig.get("reqMaxTokens") == 1024, str(mig.get("reqMaxTokens")))

        over = got.get("over") or {}
        check("a chat past its window reads as full and is flagged over",
              "full (" in (over.get("barText") or "") and "over" in (over.get("cls") or "")
              and over.get("barHidden") is False, str(over)[:200])
        ov = got.get("overflow") or {}
        check("an over-window chat is summarised in passes (no single request fits), folding in the earlier summaries",
              (ov.get("calls") or 0) >= 2 and ov.get("lastHasMarker") is True and ov.get("summary") == SUMMARY,
              f"{ov.get('calls')} calls, marker={ov.get('lastHasMarker')}")
        oc = got.get("overCancel") or {}
        check("cancelling that dialog leaves the chat and its mode untouched",
              oc.get("active") == "overchat" and oc.get("folders") == [], str(oc))
    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

server.shutdown()
stub.shutdown()
shutil.rmtree(os.path.dirname(DATA), ignore_errors=True)
sys.exit(summary())
