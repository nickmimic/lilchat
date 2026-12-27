# SPDX-License-Identifier: AGPL-3.0-or-later
"""Follow-up fixes driven in the real page (WKWebView), with a stub model.

Covers the things only the page can prove: request bodies that carry or leave
out an attached file, the line-number toggle, the search note that must stay
with its message, the date answer that must not search, the "unrelated"
heuristic on a Fed question, and folder order surviving a round trip through
the server and an export/import.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8894
STUB_PORT = 9994

fresh_data("lilchat-followups")

import store  # noqa: E402
import proxy  # noqa: E402


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = json.dumps({"object": "list", "data": [{"id": "stub", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for word in ("Noted."):
                evt = {"choices": [{"delta": {"content": word}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":1}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
stub.daemon_threads = True
threading.Thread(target=stub.serve_forever, daemon=True).start()

s = store.load_settings()
s["llmBaseUrl"] = f"http://127.0.0.1:{STUB_PORT}"
s["searxngUrl"] = f"http://127.0.0.1:{STUB_PORT}"     # never actually contacted
s["autoStartSearxng"] = False
store.save_settings(s)

modes0 = store.load_modes()
for m in modes0:
    m["model"] = "stub"
    m["readTop"] = False
    m["search"] = (m["id"] == "search")
store.save_modes(modes0)

server = start_server(PORT)

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = { bodies: [], searches: [], steps: [] };
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 9000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(50); }
    return false;
  };

  // ── stub fetch: the model server, and /search ─────────────────────────
  const realFetch = window.fetch.bind(window);
  const jsonResp = obj => new Response(JSON.stringify(obj), {
    status: 200, headers: { 'Content-Type': 'application/json' } });
  window.fetch = async (u, o) => {
    const url = String(u);
    if (url.startsWith('/search')) {
      const q = decodeURIComponent(url.match(/[?&]q=([^&]*)/)[1] || '').replace(/\+/g, ' ');
      const fresh = /[?&]fresh=1/.test(url);
      result.searches.push({ q, fresh });
      const feed = REG.queries.find(x => x.match.test(q)) || REG.queries[0];
      const body = { backend: 'searxng', results: feed.results, fallback: false };
      body.timeRange = fresh && feed.fresh ? 'month' : '';
      return jsonResp(body);
    }
    if (url.startsWith('/v1/chat/completions') || url.startsWith('/proxy/')) {
      const body = o && o.body ? JSON.parse(o.body) : {};
      result.bodies.push({
        system: (body.messages[0] && body.messages[0].role === 'system')
          ? body.messages[0].content : '',
        messages: (body.messages || []).map(m => ({ role: m.role, content: String(m.content || '') })),
      });
    }
    return realFetch(u, o);
  };

  const REG = { queries: [] };
  const feed = (match, results, fresh) => REG.queries.push({ match, results, fresh });
  // unrelated: weather when asked about the capital of France
  feed(/capital of france/i, [
    { title: 'Paris weather forecast', url: 'https://weather.example/paris',
      content: 'Cloudy with a chance of rain in the north; 14 C.', auth: false },
    { title: 'TGV timetable', url: 'https://rail.example/tgv',
      content: 'Trains depart every hour from Paris.', auth: false },
  ], false);
  // the Fed question: results that never say "US federal reserve rate hike"
  // but do say "Fed" and "rates"
  feed(/federal reserve|rate hike/i, [
    { title: 'Fed holds rates steady as inflation cools', url: 'https://reuters.example/fed',
      content: 'The Federal Reserve kept its benchmark rate unchanged on Wednesday.',
      auth: true },
    { title: 'What the FOMC decision means for mortgages', url: 'https://apnews.example/fomc',
      content: 'Rates stay put; the next Fed meeting is in January.', auth: true },
  ], false);
  // a news-style query that the stub reports as a past-month window
  feed(/latest news/i, [
    { title: 'Fed minutes released', url: 'https://reuters.example/minutes',
      content: 'Latest Fed minutes show a split on rate cuts.', auth: true },
    { title: 'Fed rate outlook', url: 'https://apnews.example/outlook',
      content: 'Latest FOMC projections.', auth: true },
  ], true);

  const say = async text => {
    $('user-input').value = text;
    $('send-btn').click();
    await waitFor(() => !isStreaming, 9000);
    await wait(150);
  };
  const clearChat = () => newChat();
  const lastBody = () => result.bodies[result.bodies.length - 1];
  const noteTexts = () => [...document.querySelectorAll('#messages .msg-row.searchnote .search-note')]
    .map(e => e.textContent);

  // ── 1. search note + warning stay with the message ────────────────────
  selectMode('search');
  await wait(300);
  clearChat();
  await wait(150);
  await say('capital of france');
  result.unrelated = {
    notes: noteTexts(),
    composerStatus: $('search-status').textContent,
    composerClass: $('search-status').className,
  };
  // switch away: the composer area must be clean in modes that do not search
  selectMode('casual');
  await wait(300);
  result.statusAfterSwitch = { text: $('search-status').textContent, cls: $('search-status').className };
  clearChat();
  await wait(120);
  selectMode('search');
  await wait(200);
  clearChat();
  await wait(120);

  // ── 1b. dots in the chat while the search is still in flight ─────────
  result.activityTypingBefore = !!$('typing-ind');
  let releaseSearch = null;
  const stubFetch = window.fetch;
  window.fetch = async (u, o) => {
    if (String(u).startsWith('/search') && String(u).includes('slowprobe')) {
      return await new Promise(res => { releaseSearch = () => res(stubFetch(u, o)); });
    }
    return stubFetch(u, o);
  };
  $('user-input').value = 'slowprobe: when is the next fed decision?';
  $('send-btn').click();
  await waitFor(() => !!releaseSearch, 4000);
  await wait(150);
  const typingEl = $('typing-ind');
  const dotEl = typingEl && typingEl.querySelector('.dot');
  const lblEl = typingEl && typingEl.querySelector('.typing-label');
  result.activity = {
    idleBefore: !result.activityTypingBefore,
    shown: !!typingEl,
    dots: typingEl ? typingEl.querySelectorAll('.dot').length : 0,
    inMessages: !!(typingEl && typingEl.closest('#messages')),
    label: lblEl ? lblEl.textContent : '',
    labelShown: !!(lblEl && !lblEl.hidden),
    composer: $('search-status').textContent,
    lastRow: !!typingEl && typingEl === $('messages').lastElementChild,
    anim: dotEl ? getComputedStyle(dotEl).animationName : '',
  };
  // Reading a page: the composer status and the chat label move together.
  setSearchStatus('Reading bbc.com…', 'busy');
  result.activity.reading = (document.querySelector('#typing-ind .typing-label') || {}).textContent || '';
  releaseSearch();
  await waitFor(() => !isStreaming, 9000);
  await wait(200);
  result.activity.after = {
    typingGone: !$('typing-ind'),
    order: [...$('messages').children].map(r => {
      if (r.id === 'typing-ind') return 'typing';
      if (r.classList.contains('searchnote')) return 'searchnote';
      if (r.classList.contains('msg-row')) return r.classList.contains('user') ? 'user' : 'assistant';
      return r.className || r.tagName;
    }),
  };
  window.fetch = stubFetch;
  clearChat();
  await wait(150);

  // ── 2. the Fed question must not be called unrelated ──────────────────
  const checkMark = proxyLogMark();
  function proxyLogMark() { return result.searches.length; }
  await say('When is the next US federal reserve rate hike?');
  result.fed = {
    notes: noteTexts(),
    searched: result.searches[result.searches.length - 1],
    lastTurn: (lastBody().messages.slice(-1)[0] || {}).content.slice(0, 60),
  };

  // ── 3. a news-style query asks for the past month ─────────────────────
  await say('latest news on the Fed');
  result.fresh = {
    searched: result.searches[result.searches.length - 1],
    notes: noteTexts().slice(-1),
    context: (lastBody().messages.slice(-1)[0] || {}).content,
    system: lastBody().system,
  };

  // ── 4. a plain date/time question never searches ──────────────────────
  const before = result.searches.length;
  await say('what time is it');
  result.date = {
    searchesAdded: result.searches.length - before,
    context: (lastBody().messages.slice(-1)[0] || {}).content,
    status: $('search-status').textContent,
  };
  const before2 = result.searches.length;
  await say("what's the date today");
  result.date2 = { searchesAdded: result.searches.length - before2 };

  // ── 5. tellDate for a mode without search ─────────────────────────────
  selectMode('casual');
  await wait(250);
  clearChat();
  await wait(120);
  const cur = (await apiGet('/api/modes')).modes;
  await apiWrite('/api/modes', 'PUT', { modes: cur.map(m =>
    (m.id === 'casual' ? { ...m, tellDate: true } : m)) });
  modes = (await apiGet('/api/modes')).modes;
  await say('hello there');
  result.tellDate = { system: (lastBody().messages[0] || {}).content || '' };

  // ── 6. attachments: Number lines, Remove, Undo, export ────────────────
  clearChat();
  await wait(120);
  pendingAttachments.push({ name: 'notes.md', text: 'alpha\nbeta\ngamma',
                            chars: 17, tokens: 5 });
  renderAttachChips();
  await wait(80);
  const pendChip = $('attach-chips').querySelector('.attach-chip');
  result.linesOff = {
    tokens: pendChip.querySelector('.chip-tokens').textContent,
    pressed: pendChip.querySelector('.chip-lines').getAttribute('aria-pressed'),
  };
  pendChip.querySelector('.chip-lines').click();
  await wait(80);
  const pendChipOn = $('attach-chips').querySelector('.attach-chip');
  result.linesOn = {
    tokens: pendChipOn.querySelector('.chip-tokens').textContent,
    pressed: pendChipOn.querySelector('.chip-lines').getAttribute('aria-pressed'),
    on: pendChipOn.querySelector('.chip-lines').classList.contains('on'),
  };
  await say('what is line 2');
  const firstTurn = (lastBody().messages.slice(-1)[0] || {}).content || '';
  const chatId = activeChatId;
  const stored = (await apiGet('/api/chats/' + chatId)).messages[0].files[0];
  result.linesSent = {
    numbered: /1: alpha\n2: beta\n3: gamma/.test(firstTurn),
    firstLine: firstTurn.split('\n')[0],
    storedFlag: stored.lineNumbers === true,
    storedText: stored.text.slice(0, 24),
  };

  // remove from context, then send: the text must be gone
  const chipEl = document.querySelector('#messages .attach-chip');
  chipEl.querySelector('.chip-toggle').click();
  await wait(300);
  await say('and now?');
  const afterRemove = (lastBody().messages.slice(-1)[0] || {}).content || '';
  const histAfterRemove = lastBody().messages.map(m => m.content).join('\n');
  result.removed = {
    inRequest: histAfterRemove.includes('--- File: notes.md ---') || histAfterRemove.includes('1: alpha'),
    chipFlag: !!document.querySelector('#messages .chip-flag'),
    exportFlag: null,
  };
  const exp1 = await apiGet('/api/export');
  result.removed.exportFlag = exp1.chats[chatId].messages[0].files[0].removed === true;
  result.removed.exportFile = exp1.chats[chatId].messages[0].files[0];

  // undo: the text must be back in the next request
  document.querySelector('#messages .attach-chip .chip-toggle').click();
  await wait(300);
  await say('back again');
  const histAfterUndo = lastBody().messages.map(m => m.content).join('\n');
  const exp2 = await apiGet('/api/export');
  result.undo = {
    inRequest: histAfterUndo.includes('--- File: notes.md ---'),
    textBack: histAfterUndo.includes('2: beta'),
    exportRemoved: exp2.chats[chatId].messages[0].files[0].removed === true,
  };

  // ── 7. folders: order, Move up/down, drag, reload, export ─────────────
  clearChat();
  await wait(100);
  const folder = { id: 'fwork', name: 'Work', open: true, order: [] };
  await saveModeFolders([...(activeMode().folders || []), folder]);
  await wait(150);
  await say('chat one');
  const c1 = activeChatId;
  clearChat(); await wait(80);
  await say('chat two');
  const c2 = activeChatId;
  clearChat(); await wait(80);
  await say('chat three');
  const c3 = activeChatId;
  await moveChatToFolder(c1, 'fwork');
  await moveChatToFolder(c2, 'fwork');
  await moveChatToFolder(c3, 'fwork');
  await wait(200);
  const domOrder = () => [...document.querySelectorAll('#chat-list .chat-item.in-folder')]
    .map(e => e.dataset.id);
  const serverOrder = async () => {
    const list = (await apiGet('/api/modes')).modes;
    const m = list.find(x => x.id === 'casual');
    const f = (m.folders || []).find(x => x.id === 'fwork');
    return f ? f.order : null;
  };
  result.folder = { ids: [c1, c2, c3], afterMove: domOrder(), stored: await serverOrder() };

  // Move up: chat three above chat two, via the same function the menu calls
  await moveChatInFolder(c3, 'fwork', -1);
  await wait(150);
  result.folder.afterUp = domOrder();
  result.folder.storedAfterUp = await serverOrder();

  // drag: chat two onto chat one (the drop handler calls this)
  await reorderChatInFolder(c2, c1, 'fwork');
  await wait(150);
  result.folder.afterDrag = domOrder();

  // "reload": re-read modes from the server, re-render, order must survive
  modes = (await apiGet('/api/modes')).modes;
  chatIndex = (await apiGet('/api/chats')).chats;
  renderChatList();
  await wait(120);
  result.folder.afterReload = domOrder();
  result.folder.storedAfterReload = await serverOrder();

  // a chat outside any folder still sorts by date (newest first), not by folder
  clearChat();
  await wait(120);
  await say('loose one');
  const c4 = activeChatId;
  await wait(150);
  const loose = [...document.querySelectorAll('#chat-list .chat-item:not(.in-folder)')]
    .map(e => e.dataset.id);
  result.folder.loose = { first: loose[0], isNewest: loose[0] === c4, all: loose, c4,
    titles: loose.map(id => (chatIndex.find(e => e.id === id) || {}).title) };

  // export carries the folder order
  const exp3 = await apiGet('/api/export');
  const casualExp = (exp3.modes || []).find(m => m.name === 'Casual');
  result.folder.export = casualExp && casualExp.folders;

  // ── 8. import rebuilds the folder order ───────────────────────────────
  const fakeExport = {
    format: 'lilchat', version: 3, modes: [{ name: 'Casual', folders: [
      { name: 'Archive', order: ['imp-a', 'imp-b'] } ] }],
    chats: {
      'imp-a': { id: 'imp-a', modeId: 'casual', title: 'Imported A', createdAt: 1700000000000,
                 messages: [{ role: 'user', content: 'a' }, { role: 'assistant', content: 'b' }] },
      'imp-b': { id: 'imp-b', modeId: 'casual', title: 'Imported B', createdAt: 1700000000001,
                 messages: [{ role: 'user', content: 'c' }, { role: 'assistant', content: 'd' }] },
    },
  };
  const realDialog = askDialog;
  askDialog = async () => ({ action: 'import', form: { 'dlg-import-mode': 'casual' } });
  const file = new File([JSON.stringify(fakeExport)], 'export.json', { type: 'application/json' });
  await importChatFiles([file]);
  askDialog = realDialog;
  await wait(400);
  const listAfter = (await apiGet('/api/modes')).modes;
  const impFolder = ((listAfter.find(m => m.id === 'casual').folders) || [])
    .find(f => f.name === 'Archive');
  result.imported = {
    activeMode: activeModeId,
    casualFolders: (listAfter.find(m => m.id === 'casual').folders || []).map(f => ({ id: f.id, name: f.name, open: f.open, order: f.order })),
    chatIndexSample: chatIndex.filter(e => e.id.startsWith('imp-')).map(e => ({ id: e.id, folderId: e.folderId, modeId: e.modeId })),
    folder: impFolder || null,
    order: impFolder ? impFolder.order : null,
    expected: ['imp-a', 'imp-b'],
    chatsPersisted: !!(chatIndex.find(e => e.id === 'imp-a') && chatIndex.find(e => e.id === 'imp-b')),
    domOrder: [...document.querySelectorAll('#chat-list .chat-item.in-folder')]
      .map(e => e.dataset.id).filter(id => id.startsWith('imp-')),
  };

  result.done = true;
  } catch (e) {
    result.error = String((e && e.stack) || e);
  }
})();
"""

window = webview.create_window("follow-ups test", f"http://127.0.0.1:{PORT}/",
                               width=900, height=700, hidden=True)


def work():
    time.sleep(3.5)
    try:
        window.evaluate_js("1")
    except Exception as e:
        print("EVAL FAILED:", e, flush=True)
    window.evaluate_js(SCENARIO)
    deadline = time.time() + 90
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
        check("follow-up scenario finished", False, "no result from the page")
    else:
        check("follow-up scenario finished", got.get("done") is True,
              str(got.get("error") or "")[:300])

        u = got.get("unrelated") or {}
        notes = " | ".join(u.get("notes") or [])
        print("      search notes:", notes[:300])
        check("an unrelated result set is flagged in that turn's note",
              "Results look unrelated to your question" in notes, notes[:200])
        check("the warning is not left in the composer",
              "unrelated" not in (u.get("composerStatus") or ""), str(u.get("composerStatus")))
        st = got.get("statusAfterSwitch") or {}
        check("switching to a mode without search clears the composer status",
              st.get("text") == "" and st.get("cls") == "", str(st))

        ac = got.get("activity") or {}
        print("      activity:", json.dumps(ac)[:400])
        check("nothing lingers in the chat before Send", ac.get("idleBefore") is True)
        check("while a search is in flight the chat shows the bouncing dots",
              ac.get("shown") is True and ac.get("dots") == 3 and ac.get("inMessages") is True
              and ac.get("anim") == "bounce" and ac.get("lastRow") is True, str(ac))
        check("the dots carry the step, same as the composer status",
              ac.get("labelShown") is True and "earch" in (ac.get("label") or "")
              and ac.get("composer") == ac.get("label"), str(ac))
        check("reading a page updates the label in the chat too",
              ac.get("reading") == "Reading bbc.com…", str(ac.get("reading")))
        aft = ac.get("after") or {}
        check("when the reply starts the dots go and the note sits above it",
              aft.get("typingGone") is True
              and (aft.get("order") or [])[:3] == ["user", "searchnote", "assistant"],
              str(aft.get("order")))

        fed = got.get("fed") or {}
        fednotes = " | ".join(fed.get("notes") or [])
        check("the Fed question is not called unrelated",
              "unrelated" not in fednotes, fednotes[:200])
        check("its search went to the backend", (fed.get("searched") or {}).get("q", "").lower().count("fed") >= 1,
              str(fed.get("searched")))
        logs = [l for l in proxy.CLIENT_LOG if l.startswith("client search-check:")]
        print("      search checks logged:", len(logs))
        for l in logs:
            print("       ", l[:200])
        fed_log = [l for l in logs if "federal" in l.lower() or "fed" in l.lower()]
        check("the comparison is logged with the words it compared",
              any("compared [" in l and "fed" in l and "results matched" in l for l in fed_log),
              str(logs[-3:])[:300])

        fr = got.get("fresh") or {}
        check("a news-style query asks for the past month",
              (fr.get("searched") or {}).get("fresh") is True, str(fr.get("searched")))
        check("the note says (past month)", "(past month)" in " | ".join(fr.get("notes") or []),
              str(fr.get("notes")))
        check("the search context carries today's date",
              "Today's date is" in (fr.get("context") or ""), (fr.get("context") or "")[:120])
        check("the context says the results are limited to the past month",
              "limited to the past month" in (fr.get("context") or ""), (fr.get("context") or "")[:160])

        d = got.get("date") or {}
        check("a plain 'what time is it' runs no search", d.get("searchesAdded") == 0, str(d))
        check("it is answered from the date line",
              "Today's date is" in (d.get("context") or "") and "local time is" in (d.get("context") or ""),
              (d.get("context") or "")[:160])
        d2 = got.get("date2") or {}
        check("'what's the date today' runs no search either", d2.get("searchesAdded") == 0, str(d2))

        td = got.get("tellDate") or {}
        check("a mode with 'Tell the model today's date' sends the line",
              "Today's date is" in (td.get("system") or ""), (td.get("system") or "")[:160])

        lo, ln = got.get("linesOff") or {}, got.get("linesOn") or {}
        check("the Number lines toggle starts off", lo.get("pressed") == "false", str(lo))
        check("turning it on shows the extra tokens on the chip",
              ln.get("on") is True and ln.get("pressed") == "true" and ln.get("tokens") != lo.get("tokens"),
              f"{lo.get('tokens')} -> {ln.get('tokens')}")
        ls = got.get("linesSent") or {}
        check("the text sent has 'N: ' on every line", ls.get("numbered") is True, str(ls)[:200])
        check("the setting is stored with the message",
              ls.get("storedFlag") is True and ls.get("storedText", "").startswith("1: alpha"),
              str(ls)[:200])

        rm = got.get("removed") or {}
        print("      exported file entry:",
              json.dumps(rm.get("exportFile") or {}, ensure_ascii=False)[:300])
        check("after Remove the file text is in no later request", rm.get("inRequest") is False, str(rm))
        check("the chip stays, marked removed", rm.get("chipFlag") is True, str(rm))
        check("the 'removed' flag is in the stored chat and the export",
              rm.get("exportFlag") is True, str(rm.get("exportFlag")))
        un = got.get("undo") or {}
        check("Undo puts the text back into the next request",
              un.get("inRequest") is True and un.get("textBack") is True, str(un))
        check("and clears the flag in the stored chat",
              un.get("exportRemoved") is False, str(un.get("exportRemoved")))

        f = got.get("folder") or {}
        ids = f.get("ids") or []
        check("chats filed into a folder keep filing order",
              f.get("afterMove") == ids and f.get("stored") == ids, str(f)[:240])
        check("Move up swaps with the chat above",
              f.get("afterUp") == [ids[0], ids[2], ids[1]] and f.get("storedAfterUp") == [ids[0], ids[2], ids[1]],
              str(f.get("afterUp")))
        check("drag reorder moves the dragged chat into place",
              f.get("afterDrag") == [ids[1], ids[0], ids[2]], str(f.get("afterDrag")))
        check("the order survives a re-read from the server",
              f.get("afterReload") == [ids[1], ids[0], ids[2]]
              and f.get("storedAfterReload") == [ids[1], ids[0], ids[2]], str(f.get("afterReload")))
        print("      loose:", json.dumps(f.get("loose"))[:400])
        check("a chat outside folders stays date-sorted (newest first)",
              (f.get("loose") or {}).get("isNewest") is True, str(f.get("loose"))[:200])
        check("the export carries the folder's chat order",
              (f.get("export") or [{}])[0].get("order") == [ids[1], ids[0], ids[2]], str(f.get("export")))

        imp = got.get("imported") or {}
        check("import creates the folder and keeps its order",
              imp.get("order") == imp.get("expected") and imp.get("chatsPersisted") is True, str(imp)[:240])
        print("      imported:", json.dumps({k: v for k, v in imp.items() if k != "folder"})[:500])
        check("the imported sidebar shows them in that order",
              imp.get("domOrder") == imp.get("expected"), str(imp.get("domOrder")))
    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

stub.shutdown()
server.shutdown()
sys.exit(summary())
