#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand-in for SearXNG: answers /search with two fixed results.

Used by tests/test_lazy_searxng.py through a `searxng` wrapper script, so the
lazy start/stop behaviour can be tested without the real engine, the network,
or a ten-second boot.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"results": [
            {"title": "Fake result one", "url": "https://www.bls.gov/cpi/", "content": "official"},
            {"title": "Fake result two", "url": "https://example.org/x", "content": "other"},
        ]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("FAKE_SEARX_PORT", "8897"))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
