# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pictures and scans in the real page: image parts, PDF page pictures, OCR.

Driven in WKWebView against a stub model server. A picture reaches an
OpenAI-compatible server as an image_url part and Claude as an image block;
a non-vision mode refuses to send it; a scanned PDF is read behind the
blocking overlay with a progress bar, after asking when it is over 10 pages.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8902
STUB_PORT = 9902

fresh_data("lilchat-vision")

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
            evt = {"choices": [{"delta": {"content": "Seen."}}]}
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
s["searxngUrl"] = f"http://127.0.0.1:{STUB_PORT}"
s["autoStartSearxng"] = False
s.setdefault("ui", {}).update({"guideShown": True, "lastMode": "casual", "gettingStartedSeeded": True})
store.save_settings(s)

modes0 = store.load_modes()
for m in modes0:
    m["model"] = "stub"
    m["vision"] = False
    m["readTop"] = False
    m["search"] = False
eyes = dict(next(m for m in modes0 if m["id"] == "casual"))
eyes.update(id="eyes", name="Eyes", model="stub-vl", vision=True, icon="svg:camera")
modes0.append(eyes)
store.save_modes(modes0)

server = start_server(PORT)

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = { bodies: [] };
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 9000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(40); }
    return false;
  };
  const TINY_PNG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
  const TINY_JPG = 'data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==';

  const realFetch = window.fetch.bind(window);
  window.fetch = async (u, o) => {
    const url = String(u);
    if (url.startsWith('/v1/chat/completions') || url.startsWith('/proxy/')) {
      let body = {};
      try { body = o && o.body ? JSON.parse(o.body) : {}; } catch { body = {}; }
      result.bodies.push({ url, body });
      if (url.startsWith('/proxy/anthropic')) {
        const sse = 'data: ' + JSON.stringify({ type: 'content_block_delta',
            delta: { type: 'text_delta', text: 'Seen.' } }) + '\n\n'
          + 'data: ' + JSON.stringify({ type: 'message_delta',
            delta: { stop_reason: 'end_turn' } }) + '\n\n'
          + 'data: [DONE]\n\n';
        return new Response(sse, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
    }
    return realFetch(u, o);
  };

  const say = async text => {
    $('user-input').value = text;
    $('send-btn').click();
    await waitFor(() => !isStreaming, 9000);
    await wait(150);
  };
  const clearChat = () => newChat();
  const lastUser = () => {
    const b = result.bodies[result.bodies.length - 1].body;
    return (b.messages || []).filter(m => m.role === 'user');
  };
  const lastBody = () => result.bodies[result.bodies.length - 1].body;
  const errText = () => ([...document.querySelectorAll('#messages .msg-row.errmsg .bubble')]
    .slice(-1)[0] || {}).textContent || '';

  // ── 1. a picture is refused where the model cannot see ────────────────
  result.stage = 1;
  selectMode('casual'); await wait(300); clearChat(); await wait(120);
  attachWith([{ name: 'cat.png', image: TINY_PNG, mime: 'image/png', width: 2, height: 2, tokens: 2 }], []);
  await wait(80);
  result.noteOff = $('attach-note').textContent;
  const before = result.bodies.length;
  $('user-input').value = 'what is in this picture?';
  $('send-btn').click();
  await wait(250);
  result.blocked = {
    err: errText(),
    bodiesAdded: result.bodies.length - before,
    stillPending: pendingAttachments.length,
    inputValue: $('user-input').value,
  };
  pendingAttachments = []; renderAttachChips();

  // ── 2. vision mode: image_url parts, kept on later turns, removed, undone
  result.stage = 2;
  selectMode('eyes'); await wait(300); clearChat(); await wait(120);
  pendingAttachments.push({ name: 'cat.png', image: TINY_PNG, mime: 'image/png', width: 2, height: 2, tokens: 2 });
  renderAttachChips(); await wait(80);
  await say('what is in this picture?');
  const b1 = lastBody();
  const user1 = lastUser().slice(-1)[0];
  const sys1 = [...(b1.messages || [])].reverse().find(m => m.role === 'system') || { content: '' };
  const stored1 = chats[activeChatId].messages[0] || {};
  const row1 = [...document.querySelectorAll('#messages .msg-row.user')].slice(-1)[0];
  const sentChip = row1.querySelector('.attach-chip');
  if (sentChip) sentChip.click();
  await wait(120);
  const viewerImg = row1.querySelector('.chip-text img');
  result.vision = {
    isArray: Array.isArray(user1.content),
    types: Array.isArray(user1.content) ? user1.content.map(p => p.type) : [],
    textPart: Array.isArray(user1.content)
      ? ((user1.content.find(p => p.type === 'text') || {}).text || '').slice(0, 40) : '',
    imageUrl: Array.isArray(user1.content)
      ? (((user1.content.find(p => p.type === 'image_url') || {}).image_url || {}).url || '') : '',
    systemIsString: typeof sys1.content === 'string',
    storedImage: ((stored1.files || [])[0] || {}).image || '',
    thumbInChip: !!(sentChip && sentChip.querySelector('.chip-thumb')),
    viewerImage: !!viewerImg,
    sentTag: (row1.querySelector('.chip-tag') || {}).textContent || '',
  };

  await say('and now?');
  const users2 = lastUser();
  result.vision.second = {
    firstIsArray: Array.isArray(users2[0].content),
    firstImages: Array.isArray(users2[0].content)
      ? users2[0].content.filter(p => p.type === 'image_url').length : 0,
    lastIsString: typeof users2[1].content === 'string',
  };

  // Remove from future requests, then put it back.
  const row1b = [...document.querySelectorAll('#messages .msg-row.user')][0];
  row1b.querySelector('.chip-toggle').click();
  await wait(200);
  await say('without it');
  const u3 = lastUser()[0];
  result.vision.removed = {
    isString: typeof u3.content === 'string',
    anyImage: Array.isArray(u3.content) && u3.content.some(p => p.type === 'image_url'),
  };
  row1b.querySelector('.chip-toggle').click();
  await wait(200);
  await say('with it again');
  const u4 = lastUser()[0];
  result.vision.undone = {
    isArray: Array.isArray(u4.content),
    images: Array.isArray(u4.content) ? u4.content.filter(p => p.type === 'image_url').length : 0,
  };

  // ── 3. Claude: an image block with base64 source ──────────────────────
  result.stage = 3;
  await apiWrite('/api/settings', 'PUT', { apiKeys: { claude: 'sk-test-key' } });
  settings = await apiGet('/api/settings');
  let cur = (await apiGet('/api/modes')).modes;
  await apiWrite('/api/modes', 'PUT', { modes: cur.map(m => m.id === 'eyes'
    ? { ...m, provider: 'claude', model: 'claude-sonnet-4-5', vision: true } : m) });
  modes = (await apiGet('/api/modes')).modes;
  selectMode('eyes'); await wait(300); clearChat(); await wait(120);
  pendingAttachments.push({ name: 'cat.png', image: TINY_PNG, mime: 'image/png', width: 2, height: 2, tokens: 2 });
  renderAttachChips(); await wait(80);
  await say('what is this?');
  const bc = result.bodies[result.bodies.length - 1];
  const uc = (bc.body.messages || []).filter(m => m.role === 'user').slice(-1)[0] || {};
  const imgBlock = Array.isArray(uc.content) ? uc.content.find(p => p.type === 'image') : null;
  result.claude = {
    url: bc.url,
    types: Array.isArray(uc.content) ? uc.content.map(p => p.type) : [],
    mediaType: imgBlock ? imgBlock.source.media_type : '',
    dataPrefix: imgBlock ? String(imgBlock.source.data).slice(0, 12) : '',
    answer: ((chats[activeChatId].messages || []).slice(-1)[0] || {}).content || '',
  };

  // ── 4. PDF page pictures: the img button, only with a vision model ────
  result.stage = 4;
  cur = (await apiGet('/api/modes')).modes;
  await apiWrite('/api/modes', 'PUT', { modes: cur.map(m => m.id === 'eyes'
    ? { ...m, provider: 'lan', model: 'stub-vl', vision: true } : m) });
  modes = (await apiGet('/api/modes')).modes;
  selectMode('eyes'); await wait(300); clearChat(); await wait(120);
  let pagesCalls = 0;
  window.__lilNativeApi = {
    pdf_pages: async (path, name, pages) => {
      pagesCalls++;
      return { images: [{ name: 'report — page 2', image: TINY_JPG, mime: 'image/jpeg',
                          width: 2, height: 2, tokens: 2, fromPage: 2 }] };
    },
    ocr_pdf: async () => ({ files: [], skipped: [] }),
  };
  pendingAttachments.push({ name: 'report.pdf', kind: 'pdf', path: '/fake/report.pdf',
    meta: { pages: 2, tables: 1, images: 1, ocr: false, truncated: false, imagePages: [2] },
    text: '--- Page 1 ---\nQuarterly report\n\n|Item|Q1|\n|---|---|\n|Revenue|120|', chars: 60, tokens: 15 });
  renderAttachChips(); await wait(100);
  const pdfChip = $('attach-chips').querySelector('.attach-chip');
  const imgBtn = pdfChip ? pdfChip.querySelector('.chip-img') : null;
  result.pdf = { hasImgButton: !!imgBtn, buttonText: imgBtn ? imgBtn.textContent : '',
                 pdfTag: (pdfChip && pdfChip.querySelector('.chip-tag') || {}).textContent || '' };
  if (imgBtn) imgBtn.click();
  await waitFor(() => pendingAttachments.length === 2, 5000);
  await wait(150);
  result.pdf.names = pendingAttachments.map(a => a.name);
  result.pdf.chips = [...$('attach-chips').querySelectorAll('.attach-chip')]
    .map(c => (c.querySelector('.chip-name') || {}).textContent || '');
  result.pdf.pagesCalls = pagesCalls;
  result.pdf.thumb = !!$('attach-chips').querySelector('.attach-chip .chip-thumb');
  await say('what does the chart on page 2 show?');
  const bp = lastBody();
  const up = lastUser().slice(-1)[0] || {};
  const savedP = (chats[activeChatId].messages[0] || {}).files || [];
  result.pdf.request = {
    isArray: Array.isArray(up.content),
    types: Array.isArray(up.content) ? up.content.map(p => p.type) : [],
    hasFileBlock: Array.isArray(up.content)
      ? ((up.content.find(p => p.type === 'text') || {}).text || '').includes('--- File: report.pdf ---') : false,
    imageUrl: Array.isArray(up.content)
      ? (((up.content.find(p => p.type === 'image_url') || {}).image_url || {}).url || '').slice(0, 40) : '',
  };
  result.pdf.saved = savedP.map(f => ({ name: f.name, kind: f.kind || '', image: !!f.image,
                                        meta: f.meta || null }));
  const rowP = [...document.querySelectorAll('#messages .msg-row.user')].slice(-1)[0];
  result.pdf.sentTags = [...rowP.querySelectorAll('.chip-tag')].map(e => e.textContent);

  // In a plain mode the button is not offered, and the note says why.
  selectMode('casual'); await wait(300); clearChat(); await wait(100);
  attachWith([{ name: 'report.pdf', kind: 'pdf', path: '/fake/report.pdf',
    meta: { pages: 1, images: 0, imagePages: [1] }, text: 'x', chars: 1, tokens: 1 }], []);
  await wait(80);
  result.pdf.casualButton = !!$('attach-chips').querySelector('.chip-img');
  attachWith([{ name: 'cat.png', image: TINY_PNG, mime: 'image/png', width: 2, height: 2, tokens: 2 }], []);
  await wait(80);
  result.pdf.noteOff = $('attach-note').textContent;
  pendingAttachments = []; renderAttachChips();

  // ── 4b. vision on: a document's pictures go along without a click ────
  result.stage = 45;
  selectMode('eyes'); await wait(300); clearChat(); await wait(100);
  let docxCalls = 0;
  window.__lilNativeApi = {
    pdf_pages: async () => ({ images: [{ name: 'report — page 2', image: TINY_JPG, mime: 'image/jpeg',
                                         width: 2, height: 2, tokens: 2 }] }),
    docx_pictures: async () => {
      docxCalls++;
      return { images: [{ name: 'brief — picture 1', image: TINY_PNG, mime: 'image/png',
                          width: 2, height: 2, tokens: 2 }] };
    },
    ocr_pdf: async () => ({ files: [], skipped: [] }),
  };
  attachWith([{ name: 'report.pdf', kind: 'pdf', path: '/fake/report.pdf',
    meta: { pages: 2, tables: 1, images: 1, ocr: false, truncated: false, imagePages: [2] },
    text: '--- Page 1 ---\nQuarterly report\n\n[1 image on this page was excluded — text only]',
    chars: 80, tokens: 20 }], []);
  await waitFor(() => pendingAttachments.length === 2, 5000);
  await wait(120);
  const pdfAutoChip = $('attach-chips').querySelector('.attach-chip');
  result.auto = {
    names: pendingAttachments.map(a => a.name),
    imgOn: !!(pdfAutoChip && pdfAutoChip.querySelector('.chip-img.on')),
    note: $('attach-note').textContent,
  };
  await say('what does the picture on page 2 show?');
  const uAuto = lastUser().slice(-1)[0] || {};
  const textAuto = Array.isArray(uAuto.content)
    ? ((uAuto.content.find(p => p.type === 'text') || {}).text || '') : '';
  const savedAuto = (chats[activeChatId].messages[0] || {}).files || [];
  result.auto.parts = Array.isArray(uAuto.content) ? uAuto.content.map(p => p.type) : [];
  result.auto.saysAttached = textAuto.includes(
    'The page picture of this PDF is attached to this message as an image');
  result.auto.savedFromDoc = (savedAuto[1] || {}).fromDoc || '';
  const rowAuto = [...document.querySelectorAll('#messages .msg-row.user')].slice(-1)[0];
  result.auto.tags = [...rowAuto.querySelectorAll('.chip-tag')].map(e => e.textContent);

  // Word: the embedded pictures, the same way.
  clearChat(); await wait(100);
  attachWith([{ name: 'brief.docx', kind: 'docx', path: '/fake/brief.docx',
    meta: { tables: 1, images: 1, truncated: false }, text: '# Brief\n\n[image]', chars: 15, tokens: 4 }], []);
  await waitFor(() => pendingAttachments.length === 2, 5000);
  await wait(120);
  result.docxAuto = { names: pendingAttachments.map(a => a.name), calls: docxCalls,
                      note: $('attach-note').textContent };
  await say('what is in the picture?');
  const uDocx = lastUser().slice(-1)[0] || {};
  const textDocx = Array.isArray(uDocx.content)
    ? ((uDocx.content.find(p => p.type === 'text') || {}).text || '') : '';
  result.docxAuto.parts = Array.isArray(uDocx.content) ? uDocx.content.map(p => p.type) : [];
  result.docxAuto.saysAttached = textDocx.includes(
    'The picture from this Word file is attached to this message as an image');
  const rowDocx = [...document.querySelectorAll('#messages .msg-row.user')].slice(-1)[0];
  result.docxAuto.tags = [...rowDocx.querySelectorAll('.chip-tag')].map(e => e.textContent);

  // The img button takes the pictures back out.
  clearChat(); await wait(100);
  attachWith([{ name: 'brief.docx', kind: 'docx', path: '/fake/brief.docx',
    meta: { tables: 1, images: 1 }, text: '# Brief\n\n[image]', chars: 15, tokens: 4 }], []);
  await waitFor(() => pendingAttachments.length === 2, 5000);
  await wait(120);
  const againChip = $('attach-chips').querySelector('.attach-chip');
  if (againChip && againChip.querySelector('.chip-img')) againChip.querySelector('.chip-img').click();
  await wait(150);
  result.docxAuto.afterToggle = pendingAttachments.map(a => a.name);

  // ── 4c. a long chip shows its whole name — no ellipsis ────────────────
  pendingAttachments = [{ name: 'quarterly-revenue-report-2026-final-v3-(copy).pdf', kind: 'pdf',
    meta: { pages: 2, tables: 2, images: 1, imagePages: [1, 2] }, text: 'x', chars: 1, tokens: 1 }];
  renderAttachChips(); await wait(100);
  const longChip = $('attach-chips').querySelector('.attach-chip');
  const longName = longChip.querySelector('.chip-name');
  result.longChip = {
    nameFits: longName.scrollWidth <= longName.clientWidth + 1,
    overflow: getComputedStyle(longName).textOverflow,
    text: longName.textContent,
    chipFits: longChip.scrollWidth <= $('input-area').clientWidth + 1,
    tags: [...longChip.querySelectorAll('.chip-tag')].map(e => e.textContent),
  };
  pendingAttachments = []; renderAttachChips();

  // ── 4d. the real flow: pick_any() → attachWith → picture pages ────────
  // (This is where a missing `path` on the picked item used to stop it.)
  result.stage = 46;
  clearChat(); await wait(80);
  let pagesArg = null;
  window.__lilNativeApi = {
    pick_any: async () => ({ cancelled: false, files: [{
        name: 'pics.pdf', kind: 'pdf', path: '/fake/pics.pdf',
        meta: { pages: 1, tables: 0, images: 1, ocr: false, truncated: false, imagePages: [1] },
        text: '--- Page 1 ---\nA page with a picture\n\n[1 image on this page was excluded — text only]',
        chars: 70, tokens: 18 }], skipped: [], pendingOcr: [], folder: null }),
    pdf_pages: async (path, name, pages) => {
      pagesArg = { path, name, pages };
      return { images: [{ name: 'pics — page 1', image: TINY_JPG, mime: 'image/jpeg',
                          width: 2, height: 2, tokens: 2 }] };
    },
  };
  await attachAny();
  await waitFor(() => pendingAttachments.some(a => a.image), 4000);
  await wait(120);
  result.picker = { names: pendingAttachments.map(a => a.name), pagesArg,
                    note: $('attach-note').textContent };
  pendingAttachments = []; renderAttachChips();

  // ── 5. scanned PDF, 3 pages: nothing else works until it is read ──────
  result.stage = 5;
  selectMode('eyes'); await wait(300); clearChat(); await wait(100);
  let ocrResolve = null;
  window.__lilNativeApi = {
    ocr_pdf: (path, name) => new Promise(res => { ocrResolve = res; }),
    pdf_pages: async () => ({ images: [] }),
  };
  const ocrRun = readPendingOcr([{ name: 'scan.pdf', path: '/fake/scan.pdf', pages: 3, imagePages: [] }]);
  await wait(250);
  const rect = $('busy').getBoundingClientRect();
  result.ocr = {
    busyShown: $('busy').classList.contains('show'),
    busyText: $('busy-text').textContent,
    covers: rect.width >= window.innerWidth && rect.height >= window.innerHeight
      && getComputedStyle($('busy')).position === 'fixed',
    zIndex: getComputedStyle($('busy')).zIndex,
    hit: (() => { const el = document.elementFromPoint(40, 40); return !!(el && el.closest && el.closest('#busy')); })(),
  };
  busyProgress(1, 3, 'Please wait — reading scanned pages (1 of 3)');
  result.ocr.barWidth = $('busy-bar').style.width;
  result.ocr.trackHidden = $('busy-track').hidden;
  result.ocr.progressText = $('busy-text').textContent;
  ocrResolve({ files: [{ name: 'scan.pdf', kind: 'pdf', text: '--- Page 1 ---\nThe scanned words',
                          chars: 30, tokens: 8,
                          meta: { pages: 3, ocr: true, tables: 0, images: 0, truncated: false } }],
                skipped: [] });
  await ocrRun;
  await wait(200);
  result.ocr.busyHiddenAfter = !$('busy').classList.contains('show');
  result.ocr.pendingNames = pendingAttachments.map(a => a.name);
  result.ocr.chipTag = ($('attach-chips').querySelector('.chip-tag') || {}).textContent || '';
  await say('summarise the scan');
  const us = lastUser().slice(-1)[0] || {};
  const rowS = [...document.querySelectorAll('#messages .msg-row.user')].slice(-1)[0];
  result.ocr.requestText = typeof us.content === 'string' ? us.content : '';
  result.ocr.sentTags = [...rowS.querySelectorAll('.chip-tag')].map(e => e.textContent);

  // ── 6. a 12-page scan: ask first (with the estimate), then scan ───────
  result.stage = 6;
  clearChat(); await wait(100);
  const realAsk = askDialog;
  let asked = null;
  askDialog = async opts => { asked = opts; return { action: 'ocr', form: {} }; };
  let ocrResolve2 = null;
  window.__lilNativeApi.ocr_pdf = (path, name) => new Promise(res => { ocrResolve2 = res; });
  const bigRun = readPendingOcr([{ name: 'bigscan.pdf', path: '/fake/big.pdf', pages: 12, imagePages: [] }]);
  await wait(250);
  result.ocrBig = {
    title: asked && asked.title,
    body: asked && asked.bodyHTML,
    actions: ((asked && asked.actions) || []).map(a => a.label),
    busyShown: $('busy').classList.contains('show'),
    busyText: $('busy-text').textContent,
  };
  ocrResolve2({ files: [], skipped: [{ name: 'bigscan.pdf', reason: 'no words found' }] });
  await bigRun;
  await wait(200);
  result.ocrBig.busyAfter = $('busy').classList.contains('show');
  result.ocrBig.note = $('attach-note').textContent;
  result.ocrBig.pending = pendingAttachments.map(a => a.name);

  // ── 7. cancelled on that dialog: no scan, no overlay, nothing attached ─
  result.stage = 7;
  let asked2 = false, called = false;
  askDialog = async () => { asked2 = true; return null; };
  window.__lilNativeApi.ocr_pdf = async () => { called = true; return { files: [], skipped: [] }; };
  await readPendingOcr([{ name: 'bigscan.pdf', path: '/fake/big.pdf', pages: 40, imagePages: [] }]);
  askDialog = realAsk;
  result.ocrCancel = { asked: asked2, called, busy: $('busy').classList.contains('show'),
                       pending: pendingAttachments.length };

  // ── 8. the editor checkbox follows the mode and the model name ────────
  result.stage = 8;
  openEditor('eyes'); await wait(250);
  result.editor = { eyes: $('e-vision').checked };
  closeEditor();
  openEditor('casual'); await wait(250);
  result.editor.casual = $('e-vision').checked;
  $('e-model-text').hidden = false;
  $('e-model-text').value = 'llava:13b';
  $('e-model-text').dispatchEvent(new Event('input'));
  result.editor.suggested = $('e-vision').checked;
  result.editor.hintVision = $('e-vision-hint').textContent;
  $('e-model-text').value = 'qwen3-8b';
  $('e-model-text').dispatchEvent(new Event('input'));
  result.editor.plainModel = $('e-vision').checked;
  result.editor.hintPlain = $('e-vision-hint').textContent;
  closeEditor();

  result.done = true;
  } catch (e) {
    result.error = String((e && e.stack) || e);
  }
})();
"""

window = webview.create_window("vision test", f"http://127.0.0.1:{PORT}/",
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
        check("vision scenario finished", False, "no result from the page")
    else:
        check("vision scenario finished", got.get("done") is True,
              str(got.get("error") or f"stuck at stage {got.get('stage')}")[:300])

        b = got.get("blocked") or {}
        check("a plain mode does not send the picture",
              b.get("bodiesAdded") == 0 and b.get("stillPending") == 1, str(b))
        check("it says why, and keeps the draft",
              "not set to see images" in (b.get("err") or "") and b.get("inputValue") == "what is in this picture?",
              str(b)[:200])
        check("the attachment note warns before sending",
              "This model can see images" in (got.get("noteOff") or ""), str(got.get("noteOff")))

        v = got.get("vision") or {}
        print("      vision parts:", v.get("types"), "| text:", v.get("textPart"))
        check("a vision mode sends text + image_url parts",
              v.get("isArray") and v.get("types") == ["text", "image_url"], str(v.get("types")))
        check("the image part carries the data URL",
              (v.get("imageUrl") or "").startswith("data:image/png;base64,"), str(v.get("imageUrl"))[:40])
        check("the text part carries the question",
              "what is in this picture" in (v.get("textPart") or ""), str(v.get("textPart")))
        check("the system message stays a plain string", v.get("systemIsString") is True)
        check("the picture is stored on the message",
              (v.get("storedImage") or "").startswith("data:image/png;base64,"), str(v)[:120])
        check("the sent chip shows a thumbnail and the 'img' tag",
              v.get("thumbInChip") is True and v.get("sentTag") == "img", str(v.get("sentTag")))
        check("clicking the chip shows the picture itself", v.get("viewerImage") is True)
        sec = v.get("second") or {}
        check("the picture is sent again on the next turn",
              sec.get("firstIsArray") is True and sec.get("firstImages") == 1, str(sec))
        check("a turn without pictures stays a plain string", sec.get("lastIsString") is True)
        rm = v.get("removed") or {}
        check("Remove takes the picture out of later requests",
              rm.get("isString") is True and rm.get("anyImage") is False, str(rm))
        un = v.get("undone") or {}
        check("the undo glyph puts it back", un.get("isArray") is True and un.get("images") == 1, str(un))

        c = got.get("claude") or {}
        print("      claude:", json.dumps(c)[:200])
        check("Claude gets an image block, not image_url",
              c.get("types") == ["text", "image"], str(c.get("types")))
        check("with the right media type and base64 data",
              c.get("mediaType") == "image/png" and c.get("dataPrefix") == "iVBORw0KGgoA", str(c)[:200])
        check("and its reply comes back through the stream", c.get("answer") == "Seen.", str(c.get("answer")))

        p = got.get("pdf") or {}
        check("a PDF with pictures gets the img button in a vision mode",
              p.get("hasImgButton") is True and p.get("buttonText") == "img", str(p)[:120])
        check("the PDF chip is tagged pdf", p.get("pdfTag") == "pdf", str(p.get("pdfTag")))
        check("clicking img adds the page picture as its own attachment",
              p.get("names") == ["report.pdf", "report — page 2"] and p.get("pagesCalls") == 1,
              str(p.get("names")))
        check("the page picture has a thumbnail in the chip row",
              p.get("thumb") is True and len(p.get("chips") or []) == 2, str(p.get("chips")))
        rq = p.get("request") or {}
        print("      pdf request:", json.dumps(rq)[:200])
        check("the request carries the PDF text and the page picture",
              rq.get("isArray") is True and rq.get("types") == ["text", "image_url"]
              and rq.get("hasFileBlock") is True
              and (rq.get("imageUrl") or "").startswith("data:image/jpeg;base64,"), str(rq)[:200])
        saved = p.get("saved") or []
        check("the message keeps the PDF's kind and meta, and the picture",
              len(saved) == 2 and saved[0].get("kind") == "pdf"
              and (saved[0].get("meta") or {}).get("imagePages") == [2]
              and saved[1].get("image") is True and saved[1].get("name") == "report — page 2",
              json.dumps(saved)[:300])
        print("      sent tags:", p.get("sentTags"))
        check("the sent chips are tagged pdf / 1 table / img sent",
              "pdf" in (p.get("sentTags") or []) and "1 table" in (p.get("sentTags") or [])
              and "img sent" in (p.get("sentTags") or [])
              and "1 img not shown" not in (p.get("sentTags") or []), str(p.get("sentTags")))
        check("a plain mode does not offer the img button", p.get("casualButton") is False)

        a = got.get("auto") or {}
        print("      auto:", json.dumps(a)[:400])
        check("with vision on, the PDF's picture page is attached without a click",
              a.get("names") == ["report.pdf", "report — page 2"] and a.get("imgOn") is True,
              str(a.get("names")))
        check("the note says the picture goes along",
              "1 picture from report.pdf go along" in (a.get("note") or ""), str(a.get("note")))
        check("the request carries the page picture as an image part",
              "image_url" in (a.get("parts") or []) and "text" in (a.get("parts") or []),
              str(a.get("parts")))
        check("the PDF text tells the model its page picture is attached",
              a.get("saysAttached") is True, str(a.get("saysAttached")))
        check("the saved picture remembers which file it came from",
              a.get("savedFromDoc") == "report.pdf", str(a.get("savedFromDoc")))
        check("the sent PDF chip is tagged 'img sent', not 'not shown'",
              "img sent" in (a.get("tags") or []) and "1 img not shown" not in (a.get("tags") or []),
              str(a.get("tags")))

        d = got.get("docxAuto") or {}
        print("      docxAuto:", json.dumps(d)[:400])
        check("a Word file's picture is attached with vision on",
              d.get("names") == ["brief.docx", "brief — picture 1"] and d.get("calls") == 1,
              str(d.get("names")))
        check("the Word request carries the picture and says so",
              "image_url" in (d.get("parts") or []) and d.get("saysAttached") is True, str(d))
        check("the Word chip is tagged docx / img sent",
              "docx" in (d.get("tags") or []) and "img sent" in (d.get("tags") or []),
              str(d.get("tags")))
        check("the img button takes the Word pictures back out",
              d.get("afterToggle") == ["brief.docx"], str(d.get("afterToggle")))

        lc = got.get("longChip") or {}
        print("      longChip:", json.dumps(lc)[:300])
        check("a chip with a long name shows the whole name",
              lc.get("nameFits") is True and lc.get("overflow") != "ellipsis"
              and lc.get("text") == "quarterly-revenue-report-2026-final-v3-(copy).pdf", str(lc))
        check("a chip with a long name and tags stays inside the column",
              lc.get("chipFits") is True, str(lc.get("chipFits")))

        pk = got.get("picker") or {}
        print("      picker:", json.dumps(pk)[:300])
        check("a PDF picked with pick_any gets its picture page straight away",
              pk.get("names") == ["pics.pdf", "pics — page 1"], str(pk.get("names")))
        check("the picture was rendered from the path the picker returned",
              (pk.get("pagesArg") or {}).get("path") == "/fake/pics.pdf"
              and (pk.get("pagesArg") or {}).get("pages") == [1], str(pk.get("pagesArg")))

        o = got.get("ocr") or {}
        print("      ocr:", json.dumps({k: v for k, v in o.items() if k != "requestText"})[:400])
        check("under 10 pages the scan starts without a question",
              o.get("busyShown") is True and "Please wait" in (o.get("busyText") or ""), str(o.get("busyText")))
        check("the overlay covers the window at the top of the stack",
              o.get("covers") is True and o.get("zIndex") == "300", f"{o.get('covers')} {o.get('zIndex')}")
        check("a click lands on the overlay, not the page behind it", o.get("hit") is True)
        check("the progress bar shows how far the scan is",
              o.get("barWidth") == "33%" and o.get("trackHidden") is False, str(o.get("barWidth")))
        check("the label says which page of how many",
              o.get("progressText") == "Please wait — reading scanned pages (1 of 3)", str(o.get("progressText")))
        check("the overlay goes away when the scan is done", o.get("busyHiddenAfter") is True)
        check("the scanned PDF is attached with its tag",
              o.get("pendingNames") == ["scan.pdf"] and o.get("chipTag") == "pdf · ocr", str(o.get("chipTag")))
        check("the request carries the OCR text under a File block",
              "--- File: scan.pdf ---" in (o.get("requestText") or "")
              and "The scanned words" in (o.get("requestText") or ""), (o.get("requestText") or "")[:120])
        check("the sent chip is tagged pdf and ocr",
              "pdf" in (o.get("sentTags") or []) and "ocr" in (o.get("sentTags") or []),
              str(o.get("sentTags")))

        ob = got.get("ocrBig") or {}
        print("      big-scan dialog:", ob.get("title"), "|", (ob.get("body") or "")[:160])
        check("over 10 pages it asks first", ob.get("title") == "This PDF is a scan"
              and ob.get("actions") == ["Cancel", "Import with OCR"], str(ob.get("actions")))
        check("the question states the page count and the time",
              "12 pages" in (ob.get("body") or "") and "about 13 seconds" in (ob.get("body") or ""),
              (ob.get("body") or "")[:200])
        check("after agreeing, the blocking overlay with the bar appears",
              ob.get("busyShown") is True and "Please wait" in (ob.get("busyText") or ""), str(ob.get("busyText")))
        check("the overlay is gone afterwards", ob.get("busyAfter") is False)
        check("a scan that yields no words is reported, not attached",
              "no words found" in (ob.get("note") or "") and ob.get("pending") == [],
              str(ob.get("note")))

        oc = got.get("ocrCancel") or {}
        check("cancelling on the question runs no scan and attaches nothing",
              oc.get("asked") is True and oc.get("called") is False and oc.get("busy") is False
              and oc.get("pending") == 0, str(oc))

        ed = got.get("editor") or {}
        check("the mode editor shows 'can see images' for the vision mode only",
              ed.get("eyes") is True and ed.get("casual") is False, str(ed))
        check("typing a vision model's name ticks the box, a plain one unticks it",
              ed.get("suggested") is True and ed.get("plainModel") is False, str(ed))
        check("the editor says what the tick is based on, and that a plain name is only a guess",
              "vision-language model from its name" in (ed.get("hintVision") or "")
              and "doesn’t say it can see images" in (ed.get("hintPlain") or ""), str(ed))

    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

stub.shutdown()
server.shutdown()
sys.exit(summary())
