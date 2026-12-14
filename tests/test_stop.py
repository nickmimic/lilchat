# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stop generation: pressing Stop must stop the model, not just the page.

A stub model streams one token every 100 ms and records the moment its
connection from lilchat closes. The test aborts like a browser does (closes the
socket) and asserts the stub saw the disconnect within about a second, i.e. the
relay closed the upstream connection instead of draining it.
"""
import http.client
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8895
STUB_PORT = 9995

fresh_data("lilchat-stop")

import store  # noqa: E402

DISCONNECTED = {"at": None, "chunks": 0}
DONE = threading.Event()


class StubModel(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for i in range(600):                     # a long generation
                evt = {"choices": [{"delta": {"content": f"tok{i} "}}]}
                self.wfile.write(f"data: {json.dumps(evt)}\n\n".encode())
                self.wfile.flush()
                DISCONNECTED["chunks"] = i + 1
                if i == 400:
                    break
                time.sleep(0.1)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # This is what a stopped generation looks like from the model side.
            DISCONNECTED["at"] = time.time()
            DONE.set()

    def log_message(self, *a):
        pass


stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubModel)
stub.daemon_threads = True
threading.Thread(target=stub.serve_forever, daemon=True).start()

s = store.load_settings()
s["llmBaseUrl"] = f"http://127.0.0.1:{STUB_PORT}"
store.save_settings(s)

server = start_server(PORT)
try:
    body = json.dumps({"model": "stub", "stream": True,
                       "messages": [{"role": "user", "content": "hello"}]}).encode()
    request = (f"POST /v1/chat/completions HTTP/1.1\r\n"
               f"Host: 127.0.0.1:{PORT}\r\n"
               "Content-Type: application/json\r\n"
               "X-Lilchat: 1\r\n"
               f"Content-Length: {len(body)}\r\n"
               "Connection: close\r\n\r\n").encode() + body

    sock = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    sock.sendall(request)
    head = sock.recv(512)
    check("stream starts", b"200" in head.split(b"\r\n")[0], head[:80])
    first = sock.recv(256)
    check("tokens arrive", b"tok" in first, first[:80])

    time.sleep(0.4)
    stopped_at = time.time()
    # What the browser does on Stop: drop the socket, no polite goodbye.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    sock.close()

    DONE.wait(timeout=3.0)
    saw = DISCONNECTED["at"]
    check("upstream connection closed after Stop", saw is not None,
          f"no disconnect seen; stub sent {DISCONNECTED['chunks']} chunks")
    if saw:
        delta = saw - stopped_at
        print(f"      upstream closed {delta * 1000:.0f} ms after the stop")
        check("closed within a second", delta < 1.5, f"{delta:.2f}s")
        check("stopped early, did not run to the end", DISCONNECTED["chunks"] < 400,
              str(DISCONNECTED["chunks"]))
finally:
    stub.shutdown()
    server.shutdown()

sys.exit(summary())
