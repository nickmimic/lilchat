# SPDX-License-Identifier: AGPL-3.0-or-later
"""The relay must survive slow models.

The regression that blanked every reply came from a 0.5 s timeout on the
upstream socket: a model that thinks before its first token made the reader
raise "cannot read from timed out object", and the reply was lost. These tests
stream a full reply through the real relay in three shapes: immediate, silent
for three seconds, and a two-second pause between chunks.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8900
STUB_PORT = 9900

fresh_data("lilchat-relay")

import store  # noqa: E402

WORDS = ["Alpha ", "beta ", "gamma ", "delta."]


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() or "{}"
        try:
            model = json.loads(raw).get("model", "fast")
        except ValueError:
            model = "fast"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            if model == "slow-first":
                time.sleep(3.0)                    # a long prefill, no bytes yet
            if model == "big":
                # Echo the size we actually received: an attachment-sized turn
                # must reach the model byte for byte.
                evt = {"choices": [{"delta": {"content": f"len={n} "}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
            for i, word in enumerate(WORDS):
                if model == "slow-chunks" and i:
                    time.sleep(2.0)                # a thinking model between tokens
                evt = {"choices": [{"delta": {"content": word}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                             b'"usage":{"completion_tokens":4}}\n\n')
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

server = start_server(PORT)


def stream(model, messages=None):
    """POST through the relay and read to the end. Returns (text, seconds)."""
    body = json.dumps({"model": model, "stream": True,
                       "messages": messages or [{"role": "user", "content": "hi"}]}).encode()
    t0 = time.time()
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    conn.request("POST", "/v1/chat/completions", body=body,
                 headers={"Host": f"127.0.0.1:{PORT}", "Content-Type": "application/json",
                          "X-Lilchat": "1"})
    resp = conn.getresponse()
    text = resp.read().decode("utf-8", "replace")
    conn.close()
    return text, time.time() - t0, len(body)


try:
    # (a) fast model
    text, took, _ = stream("fast")
    check("fast stream: every chunk arrives",
          all(w.strip() in text for w in WORDS) and "[DONE]" in text, text[:200])
    check("fast stream: usage chunk passes through", "completion_tokens" in text, text[-160:])
    check("fast stream: finishes quickly", took < 3, f"{took:.2f}s")

    # (b) three seconds of silence before the first byte
    text, took, _ = stream("slow-first")
    check("slow first token: every chunk arrives",
          all(w.strip() in text for w in WORDS) and "[DONE]" in text, text[:200])
    check("slow first token: the silence was tolerated", took >= 3.0, f"{took:.2f}s")
    check("slow first token: no error text leaked in",
          "timed out" not in text and "error" not in text.lower(), text[:200])

    # (c) two-second pauses between chunks
    text, took, _ = stream("slow-chunks")
    check("slow chunks: every chunk arrives",
          all(w.strip() in text for w in WORDS) and "[DONE]" in text, text[:300])
    check("slow chunks: pauses did not truncate the reply",
          text.count("data: ") >= len(WORDS) + 2, str(text.count("data: ")))
    check("slow chunks: total time reflects the pauses", took >= 6.0, f"{took:.2f}s")

    # (d) an attachment-sized turn: 40 KB of file text in the user message
    attachment = "--- File: big.md ---\n" + ("pear\n" * 8000)
    messages = [
        {"role": "user", "content": "what does it say in this file?\n\n" + attachment},
        {"role": "assistant", "content": "It says pear."},
        {"role": "user", "content": "how many times does it say pear?"},
    ]
    text, took, nbytes = stream("big", messages)
    check("a two-turn chat with a 40 KB attachment reaches the model intact",
          f"len={nbytes} " in text, f"sent {nbytes} bytes; got {text[:160]}")
    check("the attachment turn streams its whole reply",
          all(w.strip() in text for w in WORDS) and "[DONE]" in text, text[:200])
    check("the big turn is not slowed into a timeout", took < 3, f"{took:.2f}s")
finally:
    stub.shutdown()
    server.shutdown()

sys.exit(summary())
