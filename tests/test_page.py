# SPDX-License-Identifier: AGPL-3.0-or-later
"""Page tests inside a real WKWebView — the engine the app ships with.

Clicks and rendering can't be tested from the server side, and the regression
that blanked every reply passed 217 server checks. This drives the actual page:
a full streamed reply must appear in the bubble, a Stop must leave the partial
plus a "Stopped" note, and the next send must render its own reply.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8896
STUB_PORT = 9996

fresh_data("lilchat-page")

import store  # noqa: E402


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for word in ("One ", "two ", "three."):
                evt = {"choices": [{"delta": {"content": word}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.05)
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":3}}\n\n')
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
store.save_settings(s)
modes = store.load_modes()
for m in modes:
    m["model"] = "stub"
store.save_modes(modes)

server = start_server(PORT)

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = { steps: [] };
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 6000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(50); }
    return false;
  };
  const lastBubble = () => {
    const rows = [...document.querySelectorAll('#messages .msg-row.assistant .bubble')];
    return rows.length ? rows[rows.length - 1].textContent : null;
  };

  // deterministic replies, and an abortable slow one for the stop test
  const realFetch = window.fetch;
  result.bodies = [];
  window.fetch = (u, o) => {
    if (String(u).includes('/v1/chat/completions')) {
      const body = o && o.body ? JSON.parse(o.body) : {};
      const last = (body.messages || []).slice(-1)[0] || {};
      result.lastTurn = { role: last.role, content: String(last.content || '').slice(0, 40) };
      result.bodies.push((body.messages || []).map(m => ({
        role: m.role, content: String(m.content || '').slice(0, 70),
      })));
      // Where did the attached file's text travel in this request?
      result.fileSeen = result.fileSeen || [];
      result.fileSeen.push((body.messages || []).map(m => {
        const c = String(m.content || '');
        return { role: m.role,
                 block: c.includes('--- File: test.md ---'),
                 text: c.includes('pear') };
      }));
      const wantsSlow = /slow|passage|continue/i.test(String(last.content || ''));
      if (wantsSlow) {
        const enc = new TextEncoder();
        const stream = new ReadableStream({
          start(c) {
            let i = 0;
            const timer = setInterval(() => {
              i++;
              c.enqueue(enc.encode('data: {"choices":[{"delta":{"content":"part' + i + ' "}}]}\n\n'));
            }, 100);
            if (o.signal) {
              o.signal.addEventListener('abort', () => {
                clearInterval(timer);
                try { c.error(new DOMException('Aborted', 'AbortError')); } catch (e) {}
              });
            }
          }
        });
        return Promise.resolve(new Response(stream, { status: 200 }));
      }
      const s = 'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
              + 'data: {"choices":[{"delta":{"content":"there."}}]}\n\n'
              + 'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"completion_tokens":2}}\n\n'
              + 'data: [DONE]\n\n';
      return Promise.resolve(new Response(s, { status: 200 }));
    }
    return realFetch(u, o);
  };

  window.__phase = 'select';
  selectMode('casual');
  await wait(200);
  newChat();
  await wait(200);

  // 1. a normal send renders the whole reply
  window.__phase = 'send-normal';
  document.getElementById('user-input').value = 'hello';
  await send('hello');
  window.__phase = 'send-normal-returned';
  await wait(200);
  result.steps.push({ name: 'normal', text: lastBubble() });

  // 2. stop mid-reply, then a new send (send() resolves when the abort lands)
  const stoppedJob = send('slow please');
  await wait(500);
  stopGeneration();
  await stoppedJob;
  await wait(300);
  result.steps.push({
    name: 'stopped',
    text: lastBubble(),
    note: (document.querySelector('.truncated-note') || {}).textContent || '',
    streaming: isStreaming,
  });

  const before = document.querySelectorAll('#messages .msg-row.assistant').length;
  send('hello again');
  await waitFor(() => document.querySelectorAll('#messages .msg-row.assistant').length > before);
  await wait(200);
  result.steps.push({ name: 'after-stop', text: lastBubble(), lastTurn: result.lastTurn });

  // ── the exact sequence from the bug report ───────────────────────────
  newChat();
  await wait(200);
  const first = send('Recite the longest passage from the bible that you know.');
  await wait(450);
  stopGeneration();
  await first;
  await wait(200);

  await send('hi');                       // answered as a fresh turn
  await wait(200);

  const cont1 = send('Continue');
  await wait(450);
  stopGeneration();
  await cont1;
  await wait(200);

  const cont2 = send('Continue');
  await wait(450);
  stopGeneration();
  await cont2;
  await wait(200);

  await send('hi again');
  await wait(300);

  const final = result.bodies[result.bodies.length - 1] || [];
  result.sequence = {
    final,
    alternating: final.every((m, i) => i === 0 || m.role !== final[i - 1].role),
    lastIsMine: final.length > 0 && final[final.length - 1].role === 'user'
                && final[final.length - 1].content === 'hi again',
    stoppedKept: final.some(m => m.role === 'assistant' && m.content.includes('part')),
    count: final.length,
  };
  // ── attachments must survive the turn that carried them ──────────────
  newChat();
  await wait(200);
  const FILE_TEXT = 'pear\npear\npear\nsaid the file.\n';
  pendingAttachments = [{ name: 'test.md', text: FILE_TEXT,
                          chars: FILE_TEXT.length,
                          tokens: Math.max(1, Math.round(FILE_TEXT.length / 4)) }];
  renderAttachChips();
  const beforeAttach = result.fileSeen.length;
  await send('what does it say in this file?');
  await wait(300);

  // a message with an attachment must look like any other user message
  const rect = el => el.getBoundingClientRect();
  const measure = row => {
    const bubble = row.querySelector('.bubble');
    const chips = row.querySelector('.attach-chips');
    const rb = rect(row), bb = rect(bubble);
    return {
      rightGap: Math.round(rb.right - bb.right),
      chips: chips ? { below: rect(chips).top >= bb.bottom - 1,
                       rightGap: Math.round(rb.right - rect(chips).right),
                       count: chips.querySelectorAll('.attach-chip').length } : null,
    };
  };
  const userRows = () => [...document.querySelectorAll('#messages .msg-row.user')];
  const withChips = userRows().slice(-1)[0];
  result.layout = { withChips: measure(withChips) };

  const attachIdx = beforeAttach;          // the request that carried the file
  const firstTurn = (result.fileSeen[attachIdx] || []).slice(-1)[0] || {};

  await send('how many times is it mentioned?');
  await wait(300);
  const followIdx = result.fileSeen.length - 1;
  const follow = result.fileSeen[followIdx] || [];
  result.layout.plain = measure(userRows().slice(-1)[0]);   // no attachments

  const chat = chats[activeChatId];
  const stored = chat.messages[0] || {};
  result.attach = {
    firstTurn,
    followTurns: follow,
    followLast: (result.bodies[followIdx] || []).slice(-1)[0] || {},
    storedText: (stored.files && stored.files[0] && stored.files[0].text || ''),
    storedName: (stored.files && stored.files[0] && stored.files[0].name) || '',
    leftovers: follow.filter(t => t.block).length,
    blockHasText: follow.some(t => t.block && t.text),
  };

  // remove it from context, then ask again: the text must be gone from the
  // request while the chip (and the chat) still carry it
  const chipBtn = withChips.querySelector('.chip-toggle');
  if (chipBtn) chipBtn.click();
  await wait(150);
  const removedChip = {
    off: withChips.querySelector('.attach-chip').classList.contains('off'),
    label: (withChips.querySelector('.chip-flag') || {}).textContent || '',
    glyph: chipBtn.textContent,       // the undo glyph while it is removed
  };
  await send('and now?');
  await wait(300);
  const afterRemove = result.fileSeen[result.fileSeen.length - 1] || [];
  result.removed = {
    chip: removedChip,
    inRequest: afterRemove.some(t => t.block),
    textStillSaved: (chats[activeChatId].messages[0].files || [])[0].text.length > 0,
  };
  result.removed.undoGlyph = removedChip.glyph;
  if (chipBtn) chipBtn.click();            // put it back
  await wait(150);
  result.removed.backGlyph = chipBtn.textContent;
  result.removed.offAfterUndo = withChips.querySelector('.attach-chip').classList.contains('off');

  result.done = true;
  } catch (e) {
    result.error = String((e && e.stack) || e);
  }
})();
"""

window = webview.create_window("page test", f"http://127.0.0.1:{PORT}/",
                               width=900, height=700, hidden=True)


def work():
    time.sleep(4)                                  # let init settle
    try:
        window.evaluate_js("1")                    # is the page alive?
    except Exception as e:
        print("EVAL FAILED:", e, flush=True)
    window.evaluate_js(SCENARIO)
    deadline = time.time() + 25
    got = None
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            raw = window.evaluate_js("JSON.stringify(window.__result || null)")
        except Exception:
            continue
        if raw and raw != "null":
            got = json.loads(raw)          # keep the latest partial
            if got.get("done") is True or got.get("error"):
                break
    if not got:
        state = "?"
        try:
            state = window.evaluate_js(
                "JSON.stringify({phase: window.__phase, streaming: isStreaming,"
                " rows: document.querySelectorAll('#messages .msg-row').length,"
                " last: (() => { const b=[...document.querySelectorAll('#messages .msg-row.assistant .bubble')];"
                " return b.length ? b[b.length-1].textContent.slice(0,80) : null; })()})")
        except Exception:
            pass
        check("page scenario finished", False, f"no result; state={state}")
    else:
        check("page scenario finished", got.get("done") is True,
              str(got.get("error") or got)[:300])
        steps = {s["name"]: s for s in got.get("steps", [])}
        check("normal send renders the full reply",
              (steps.get("normal", {}).get("text") or "").strip() == "Hello there.",
              str(steps.get("normal"))[:160])
        stopped = steps.get("stopped", {})
        check("stopped reply keeps its partial text",
              "part1" in (stopped.get("text") or ""), str(stopped)[:160])
        check("stopped reply shows a Stopped note",
              "Stopped" in (stopped.get("note") or ""), str(stopped.get("note"))[:120])
        check("composer is free after stop", stopped.get("streaming") is False, str(stopped))
        after = steps.get("after-stop", {})
        check("a new send after a stop renders its own reply",
              (after.get("text") or "").strip() == "Hello there.", str(after)[:160])
        check("that request ended on the user's new message",
              (after.get("lastTurn") or {}).get("content") == "hello again", str(after.get("lastTurn")))

        # ── the reported sequence: stop / hi / Continue / stop / Continue / hi
        seq = got.get("sequence") or {}
        print("      request bodies sent by the page:")
        for i, body in enumerate(got.get("bodies", [])):
            print(f"        [{i}] " + " | ".join(f"{m['role']}: {m['content'][:34]!r}" for m in body))
        check("roles alternate in the final request", seq.get("alternating") is True,
              str(seq.get("final"))[:300])
        check("the final request ends with my message", seq.get("lastIsMine") is True,
              str(seq.get("final", [])[-1:])[:200])
        check("the stopped partials are in the history as assistant turns",
              seq.get("stoppedKept") is True, str(seq.get("count")))

        # ── attachments: the turn that carried the file, and the one after ──
        att = got.get("attach") or {}
        print("      attachment requests:",
              json.dumps(att.get("followTurns") or [])[:400])
        check("the turn that carried the file sends its text",
              (att.get("firstTurn") or {}).get("block") is True, str(att.get("firstTurn")))
        check("the next turn still sends the file text in turn 1",
              any(t.get("block") for t in (att.get("followTurns") or [])), str(att.get("followTurns")))
        check("the next turn is the new question, without the file",
              (att.get("followLast") or {}).get("role") == "user"
              and not (att.get("followLast") or {}).get("block"), str(att.get("followLast")))
        check("exactly one history turn carries the file text",
              (att.get("leftovers") or 0) == 1 and att.get("blockHasText") is True,
              str(att.get("leftovers")) + " turn(s)")
        check("the file text is stored with the message",
              "pear" in (att.get("storedText") or "") and (att.get("storedName") or "") == "test.md",
              str(att.get("storedName")) + " / " + str(len(att.get("storedText") or "")))

        rem = got.get("removed") or {}
        check("removing a file marks its chip", (rem.get("chip") or {}).get("off") is True,
              str(rem.get("chip")))
        check("the chip says 'removed'", (rem.get("chip") or {}).get("label") == "removed",
              str(rem.get("chip")))
        check("a removed file is left out of later requests", rem.get("inRequest") is False,
              str(rem))
        check("the chat still keeps the removed file's text", rem.get("textStillSaved") is True, str(rem))
        check("the chip offers an undo", (rem.get("undoGlyph") or "") == "\u21ba", str(rem))
        check("undo puts the file back in context",
              rem.get("backGlyph") == "\u2715" and rem.get("offAfterUndo") is False, str(rem))

        # ── layout: attachments must not change the alignment ──
        lay = got.get("layout") or {}
        wc = (lay.get("withChips") or {})
        pl = (lay.get("plain") or {})
        print("      layout:", json.dumps(lay))
        check("a message with attachments is right-aligned like any other",
              abs((wc.get("rightGap") or 0) - (pl.get("rightGap") or 0)) <= 2,
              f"with chips {wc.get('rightGap')} px from the edge, plain {pl.get('rightGap')} px")
        check("its chips sit below the bubble, not beside it",
              (wc.get("chips") or {}).get("below") is True, str(wc.get("chips")))
        check("the chips are flush with the bubble's right edge",
              abs(((wc.get("chips") or {}).get("rightGap") or 0) - (wc.get("rightGap") or 0)) <= 2,
              str(wc.get("chips")))
    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

stub.shutdown()
server.shutdown()
sys.exit(summary())
