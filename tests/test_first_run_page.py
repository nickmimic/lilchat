# SPDX-License-Identifier: AGPL-3.0-or-later
"""First-run behaviour, in the real WKWebView against an empty data dir.

A fresh install must open on the Getting Started guide with its text already
on screen; the model dropdown must not pretend a model is chosen; the red
banner must offer a picker when there is a choice and a plain message when the
server is unreachable; and the wheel must not be swallowed once an operation
has finished (the busy overlay used to leave a window-level preventDefault
behind for the rest of the session).
"""
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8893
STUB_PORT = 9993

fresh_data("lilchat-first-run")

import store  # noqa: E402
import proxy  # noqa: E402

# The "model server": one model at first, more when the page asks it to change.
MODELS = ["qwen3-8b"]


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/v1/models":
            return self._json({"object": "list",
                               "data": [{"id": m, "object": "model"} for m in MODELS]})
        if parsed.path == "/__models":
            # Test switch: the page cannot edit this Python list itself.
            want = urllib.parse.parse_qs(parsed.query).get("list", [""])[0]
            MODELS[:] = [m for m in want.split(",") if m] or ["qwen3-8b"]
            proxy._models_cache.clear()
            return self._json({"ok": True, "models": MODELS})
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for word in ("Hello ", "there."):
                evt = {"choices": [{"delta": {"content": word}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":2}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
stub.daemon_threads = True
threading.Thread(target=stub.serve_forever, daemon=True).start()

# A fresh install: settings exist but nothing has ever been chosen.
s = store.load_settings()
s["llmBaseUrl"] = f"http://127.0.0.1:{STUB_PORT}"
store.save_settings(s)
check("fresh data dir starts with no modes file",
      not os.path.exists(os.path.join(os.environ["LILCHAT_DATA_DIR"], "modes.json")))

server = start_server(PORT)

# The race from the bug report, at the server: the page asks for /api/modes and
# /api/chats at the same time, and the chat list used to be answered before the
# guide chat had been seeded. Ask for the chat list FIRST, before any /api/modes.
import urllib.request  # noqa: E402
with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/chats", timeout=5) as r:
    first_list = json.loads(r.read().decode())
check("the very first /api/chats already includes the guide chat",
      any(c.get("id") == "start-chat" for c in first_list.get("chats", [])),
      str([c.get("id") for c in first_list.get("chats", [])]))

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = { steps: [] };
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 9000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(50); }
    return false;
  };

  // 1. what the very first paint contained (captured by reportFirstPaint)
  result.firstPaint = window.__firstPaint || null;

  // 2. one model on offer: it must be saved to every mode that has none
  await waitFor(() => modes.filter(m => m.id !== 'start').every(m => m.model), 7000);
  result.modesAfterAuto = modes.map(m => ({ id: m.id, model: m.model }));
  result.bannerAfterAuto = $('model-banner').classList.contains('show');

  // 3. the wheel: idle, busy, and after busy
  const wheelProbe = () => {
    const out = [];
    for (const [dx, dy] of [[0, 3.5], [0.25, 12.75], [0, -40.5], [0, 120]]) {
      const ev = new WheelEvent('wheel', {
        deltaX: dx, deltaY: dy, deltaMode: 0, bubbles: true, cancelable: true });
      $('messages').dispatchEvent(ev);
      out.push({ dx, dy, prevented: ev.defaultPrevented });
    }
    return out;
  };
  result.wheelIdle = wheelProbe();
  busyOn('Test');
  await wait(40);
  result.wheelBusy = wheelProbe();
  busyOff();
  await wait(40);
  result.wheelAfterBusy = wheelProbe();
  await withBusy('Test', async () => { await wait(30); });
  result.wheelAfterWithBusy = wheelProbe();
  result.busyTrapCleared = busyWheelTrap === null && busyKeyTrap === null;

  // 4. scroll diagnostics: records every wheel event, then posts them
  window.__scrollDiagMs = 400;
  startScrollDiagnostics();
  await wait(60);
  wheelProbe();
  await wait(700);
  result.diagStatus = $('scroll-diag-status').textContent;

  // 5. the Latest pill has its own row above the composer, never on top of it
  showLatest(true);
  await wait(40);
  const lr = $('latest-btn').getBoundingClientRect();
  const sr = $('search-row').getBoundingClientRect();
  result.pill = {
    visible: !$('latest-btn').hidden && lr.height > 0,
    bottom: lr.bottom, searchTop: sr.top,
    overlapsStatus: lr.bottom > sr.top + 0.5 && lr.top < sr.bottom,
    rightAligned: Math.abs(lr.right - sr.right) < 40,
  };
  showLatest(false);

  // 6. several models: the banner itself offers the picker
  await fetch('http://127.0.0.1:9993/__models?list=qwen3-8b,qwen3-32b,llama3', { mode: 'no-cors' });
  const cur = (await (await fetch('/api/modes')).json()).modes;
  await apiWrite('/api/modes', 'PUT', { modes: cur.map(m => ({ ...m, model: '' })) });
  modes = (await apiGet('/api/modes')).modes;
  modelOffer = null;
  selectMode('casual');
  await waitFor(() => !$('banner-model').hidden, 6000);
  result.banner = {
    shown: $('model-banner').classList.contains('show'),
    text: $('banner-text').textContent,
    selectVisible: !$('banner-model').hidden,
    options: [...$('banner-model').options].map(o => o.textContent),
    value: $('banner-model').value,
    savedBefore: modeById('casual').model,
  };
  // pick from the banner: saved at once, banner gone
  $('banner-model').value = 'qwen3-32b';
  $('banner-model').dispatchEvent(new Event('change'));
  await waitFor(() => modeById('casual').model === 'qwen3-32b', 6000);
  await wait(200);
  result.banner.chosen = modeById('casual').model;
  result.banner.hiddenAfterChoose = !$('model-banner').classList.contains('show');
  result.banner.othersUntouched = modes.filter(m => m.id !== 'casual' && m.id !== 'start')
                                        .map(m => ({ id: m.id, model: m.model }));

  // ...and "hi" works straight away
  $('user-input').value = 'hi';
  $('send-btn').click();
  await waitFor(() => {
    const b = [...document.querySelectorAll('#messages .msg-row.assistant .bubble')];
    return b.length && b[b.length - 1].textContent.includes('Hello there.');
  }, 9000);
  const bubbles = [...document.querySelectorAll('#messages .msg-row.assistant .bubble')];
  result.hi = {
    reply: bubbles.length ? bubbles[bubbles.length - 1].textContent.trim() : '',
    errorRows: [...document.querySelectorAll('#messages .msg-row.errmsg')].map(e => e.textContent),
  };

  // 7. the editor shows a placeholder, not a silently chosen first model
  openEditor('search');
  await waitFor(() => modelsReady, 6000);
  await wait(100);
  result.editor = {
    value: $('e-model-select').value,
    first: ($('e-model-select').options[0] || {}).textContent,
    hint: $('e-model-hint').textContent,
    saved: modeById('search').model,
  };
  closeEditor();

  // 8. detection failure is a plain sentence, not a silent empty list
  await apiWrite('/api/settings', 'PUT', { llmBaseUrl: 'http://127.0.0.1:9' });
  settings = await apiGet('/api/settings');
  const cur2 = (await (await fetch('/api/modes')).json()).modes;
  await apiWrite('/api/modes', 'PUT', { modes: cur2.map(m => (m.id === 'casual' ? { ...m, model: '' } : m)) });
  modes = (await apiGet('/api/modes')).modes;
  modelOffer = null;
  selectMode('casual');
  await waitFor(() => /Could not reach/.test($('banner-text').textContent), 8000);
  result.unreachable = {
    shown: $('model-banner').classList.contains('show'),
    text: $('banner-text').textContent,
    selectHidden: $('banner-model').hidden,
  };

  // 9. Getting Started never asks for a model
  selectMode('start');
  await wait(150);
  result.guide = {
    banner: $('model-banner').classList.contains('show'),
    needs: needsModel(modeById('start')),
    rows: document.querySelectorAll('#messages .msg-row').length,
  };

  result.done = true;
  } catch (e) {
    result.error = String((e && e.stack) || e);
  }
})();
"""

window = webview.create_window("first-run test", f"http://127.0.0.1:{PORT}/",
                               width=900, height=700, hidden=True)


def work():
    time.sleep(3.5)
    try:
        window.evaluate_js("1")
    except Exception as e:
        print("EVAL FAILED:", e, flush=True)
    window.evaluate_js(SCENARIO)
    deadline = time.time() + 70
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
        check("first-run scenario finished", False, "no result from the page")
    else:
        check("first-run scenario finished", got.get("done") is True,
              str(got.get("error") or "")[:300])

        fp = got.get("firstPaint") or {}
        print("      first paint:", json.dumps(fp))
        check("the guide chat is the one open on first paint", fp.get("chat") == "start-chat", str(fp))
        check("its text is already rendered (no click, no mode switch)",
              (fp.get("rows") or 0) >= 5 and "Welcome to lilchat" in (fp.get("firstText") or ""),
              f"rows={fp.get('rows')} first={fp.get('firstText')!r}")
        check("the first paint shows no 'Set a model' banner", fp.get("banner") is False, str(fp))
        check("the guide chat was in the very first chat list", fp.get("guide") is True, str(fp))

        auto = {m["id"]: m["model"] for m in got.get("modesAfterAuto") or []}
        check("one detected model is saved to Casual", auto.get("casual") == "qwen3-8b", str(auto))
        check("one detected model is saved to Search", auto.get("search") == "qwen3-8b", str(auto))
        check("Getting Started keeps no model", auto.get("start") == "", str(auto.get("start")))
        check("no banner is needed once the model is saved",
              got.get("bannerAfterAuto") is False)

        w = got.get("wheelIdle") or []
        check("fractional trackpad wheel events are not cancelled when idle",
              len(w) == 4 and not any(e["prevented"] for e in w), str(w))
        wb = got.get("wheelBusy") or []
        check("the busy overlay blocks the wheel while it is up",
              len(wb) == 4 and all(e["prevented"] for e in wb), str(wb))
        wa = got.get("wheelAfterBusy") or []
        check("the wheel works again after the busy overlay closes",
              len(wa) == 4 and not any(e["prevented"] for e in wa), str(wa))
        ww = got.get("wheelAfterWithBusy") or []
        check("still free after a real withBusy operation",
              len(ww) == 4 and not any(e["prevented"] for e in ww), str(ww))
        check("no wheel trap is left installed", got.get("busyTrapCleared") is True)

        check("scroll diagnostics reported how many events it logged",
              "4 wheel events" in (got.get("diagStatus") or ""), str(got.get("diagStatus")))
        log = [l for l in proxy.CLIENT_LOG if l.startswith("client scroll:")]
        check("scroll diagnostics wrote each wheel event to the app log",
              len(log) >= 4 and any('"dy": 3.5' in l for l in log) and any('"mode": 0' in l for l in log),
              str(log[:2])[:200])

        pill = got.get("pill") or {}
        check("the Latest pill is visible when shown", pill.get("visible") is True, str(pill))
        check("the Latest pill sits above the composer, not on its text",
              pill.get("overlapsStatus") is False and pill.get("bottom", 1e9) <= pill.get("searchTop", 0) + 0.5,
              str(pill))

        b = got.get("banner") or {}
        check("with several models the banner shows a dropdown",
              b.get("shown") is True and b.get("selectVisible") is True, str(b))
        check("the dropdown starts on the placeholder, not on a model",
              b.get("value") == "" and (b.get("options") or [""])[0] == "Choose a model…", str(b))
        check("no model is saved until one is chosen", b.get("savedBefore") == "", str(b))
        check("the dropdown lists every detected model",
              [o for o in (b.get("options") or [])[1:]] == ["qwen3-8b", "qwen3-32b", "llama3"], str(b.get("options")))
        check("choosing in the banner saves the model", b.get("chosen") == "qwen3-32b", str(b))
        check("the banner disappears once the model is saved",
              b.get("hiddenAfterChoose") is True, str(b))
        check("other modes without a model are left alone",
              all(m["model"] == "" for m in (b.get("othersUntouched") or [])), str(b.get("othersUntouched")))

        hi = got.get("hi") or {}
        check("'hi' gets a reply after choosing from the banner",
              (hi.get("reply") or "").strip() == "Hello there." and not hi.get("errorRows"), str(hi))

        ed = got.get("editor") or {}
        check("the editor dropdown shows 'Select a model…' when none is saved",
              ed.get("value") == "" and ed.get("first") == "Select a model…", str(ed))
        check("opening the editor does not save a model by itself",
              ed.get("saved") == "", str(ed.get("saved")))

        un = got.get("unreachable") or {}
        check("an unreachable model server is a plain sentence",
              un.get("shown") is True and "Could not reach the model server at" in (un.get("text") or "")
              and un.get("selectHidden") is True, str(un))

        g = got.get("guide") or {}
        check("Getting Started shows no model banner", g.get("banner") is False and g.get("needs") is False, str(g))
        check("Getting Started shows its messages", (g.get("rows") or 0) >= 5, str(g))
    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

stub.shutdown()
server.shutdown()
sys.exit(summary())
