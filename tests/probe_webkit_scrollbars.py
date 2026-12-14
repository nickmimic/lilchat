# SPDX-License-Identifier: AGPL-3.0-or-later
"""What WKWebView actually does with the page's scrollbars.

Answers, with numbers from the shipping engine rather than an assumption:

  * does it honour ::-webkit-scrollbar at all?
  * what does it reserve for a scrollbar with our CSS vs a 40 px one?
  * is `color-scheme` visible to the engine (it selects the dark scroller)?
  * does the icon grid fit its popover width, or does it scroll sideways?

Run it while dist/lilchat.app is open:

    open dist/lilchat.app
    .venv/bin/python tests/probe_webkit_scrollbars.py
"""
import json
import os
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
PORT = 8889

PROBE = r"""
(() => {
  const out = {};
  const cs = getComputedStyle(document.documentElement);
  out.colorScheme = cs.colorScheme || cs.getPropertyValue('color-scheme');
  out.darkQuery = matchMedia('(prefers-color-scheme: dark)').matches;

  // A scroller with the page's own CSS: how much room does the bar take?
  const a = document.createElement('div');
  a.style.cssText = 'position:fixed;left:-9999px;top:0;width:300px;height:120px;overflow-y:scroll';
  a.innerHTML = '<div style="height:900px"></div>';
  document.body.appendChild(a);
  out.reservedWithPageCss = a.offsetWidth - a.clientWidth;

  // Same scroller with a deliberately huge scrollbar, to see if the engine
  // reads ::-webkit-scrollbar at all.
  a.id = 'scprobe';
  const st = document.createElement('style');
  st.textContent = '#scprobe::-webkit-scrollbar{width:40px;height:40px}';
  document.head.appendChild(st);
  out.reservedWith40px = a.offsetWidth - a.clientWidth;

  // And with the property WebKit does understand.
  st.textContent = '#scprobe{scrollbar-width:thin}';
  out.reservedWithThin = a.offsetWidth - a.clientWidth;
  a.remove(); st.remove();

  // The icon picker: does its grid fit the popover, or overflow sideways?
  const pop = document.createElement('div');
  pop.className = 'icon-pop';
  pop.style.cssText = 'position:fixed;left:-9999px;top:0;width:322px';
  const grid = document.createElement('div');
  grid.className = 'icon-grid';
  for (let i = 0; i < 50; i++) {
    const cell = document.createElement('button');
    cell.className = 'icon-cell';
    cell.innerHTML = '<svg class="mi" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/></svg>';
    grid.appendChild(cell);
  }
  pop.appendChild(grid);
  document.body.appendChild(pop);
  out.iconGrid = { client: grid.clientWidth, scroll: grid.scrollWidth,
                   hscroll: grid.scrollWidth > grid.clientWidth,
                   columns: getComputedStyle(grid).gridTemplateColumns.split(' ').length };
  pop.remove();

  // The real chat pane, as rendered right now.
  const m = document.getElementById('messages');
  if (m) out.messages = { client: m.clientWidth, reserved: m.offsetWidth - m.clientWidth };
  const cl = document.getElementById('chat-list');
  if (cl) out.chatList = { client: cl.clientWidth, reserved: cl.offsetWidth - cl.clientWidth };
  return JSON.stringify(out);
})()
"""


def main() -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=3) as r:
            if r.status != 200:
                raise OSError
    except Exception:
        print(f"No lilchat answering on {PORT}. Start it first: open dist/lilchat.app")
        return 1

    import webview

    win = webview.create_window("scroll probe", f"http://127.0.0.1:{PORT}/",
                                width=820, height=600, hidden=True)
    result = {}

    def work():
        time.sleep(4)
        try:
            result["raw"] = win.evaluate_js(PROBE)
        except Exception as e:                     # noqa: BLE001
            result["error"] = str(e)
        win.destroy()

    threading.Thread(target=work, daemon=True).start()
    webview.start(gui="cocoa")

    if "error" in result:
        print("probe failed:", result["error"])
        return 1
    data = json.loads(result["raw"])
    print(json.dumps(data, indent=2))
    print()
    print(f"::-webkit-scrollbar is {'HONOURED' if data['reservedWith40px'] > 30 else 'IGNORED'}"
          f" (reserved {data['reservedWithPageCss']} px with the page's 14 px style,"
          f" {data['reservedWith40px']} px with a 40 px test style)")
    print(f"scrollbar-width IS honoured: auto reserves {data['reservedWithPageCss']} px,"
          f" thin reserves {data['reservedWithThin']} px")
    print(f"color-scheme reported as {data.get('colorScheme')!r};"
          f" system dark = {data.get('darkQuery')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
