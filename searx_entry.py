# SPDX-License-Identifier: AGPL-3.0-or-later
"""Entry point for the frozen SearXNG that ships inside lilchat.app.

SearXNG resolves its templates, static files and default settings relative to
its own package directory, so the package is shipped as real files next to the
executable rather than compiled into an archive. That keeps those paths honest
and makes the engine list, plugins and translations plain to inspect — which
matters for a program distributed under the AGPL.
"""
import os
import sys

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

# Only used when the binary is run by hand; lilchat itself always points
# SEARXNG_SETTINGS_PATH at ~/Library/Application Support/lilchat/searxng.
os.environ.setdefault(
    "SEARXNG_SETTINGS_PATH", os.path.join(BASE, "searx", "settings.yml"))

import searx.webapp  # noqa: E402  (needs the sys.path change above)

if __name__ == "__main__":
    searx.webapp.run()
