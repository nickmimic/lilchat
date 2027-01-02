# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Trash in the real page, in the WKWebView the app ships with.

Drives the actual UI: the ✕ on a chat asks before deleting, Cancel changes
nothing, Delete moves the chat to the Trash, Settings lists it and restores
it, and both permanent paths ("Delete forever", "Empty Trash…") warn first.
"""
import json
import os
import shutil
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, fresh_data, start_server, summary  # noqa: E402

PORT = 8908
DATA = fresh_data("lilchat-trash-page")

import store  # noqa: E402

store.ensure_layout()
store.load_modes()                       # seeds Casual, Search and the guide
s = store.load_settings()
s["ui"]["lastMode"] = "casual"
store.save_settings(s)
for cid, title in (("t1", "First to delete"), ("t2", "Second to delete")):
    store.put_chat({"id": cid, "modeId": "casual", "title": title,
                    "messages": [{"role": "user", "content": f"hello {cid}"},
                                 {"role": "assistant", "content": "hi there"}]})

server = start_server(PORT)

import webview  # noqa: E402

SCENARIO = r"""
(async () => {
  const result = { steps: [] };
  window.__result = result;
  try {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const waitFor = async (fn, ms = 8000) => {
    const until = Date.now() + ms;
    while (Date.now() < until) { if (fn()) return true; await wait(50); }
    return false;
  };
  const q = s => document.querySelector(s);
  const qa = s => [...document.querySelectorAll(s)];
  const chatRow = id => q(`.chat-item[data-id="${id}"]`);
  const dialogBtn = label => qa('#dialog-actions button').find(b => b.textContent.trim() === label);
  const trashJson = async () => ((await (await fetch('/api/trash')).json()).items || []);
  const openSettings = async () => {
    if (!q('#settings-overlay').classList.contains('open')) q('#rail-settings').click();
    await waitFor(() => q('#settings-overlay').classList.contains('open'));
  };
  const closeSettings = async () => {
    if (q('#settings-overlay').classList.contains('open')) q('#close-settings').click();
    await waitFor(() => !q('#settings-overlay').classList.contains('open'));
  };

  // ── the seeded chats are on screen
  await waitFor(() => !!chatRow('t1') && !!chatRow('t2'));
  result.loaded = { t1: !!chatRow('t1'), t2: !!chatRow('t2') };

  // ── 1. clicking ✕ warns; Cancel keeps the chat
  chatRow('t1').querySelector('.chat-item-act.del').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  const warn = {
    title: q('#dialog-title').textContent,
    body: q('#dialog-body').textContent,
    buttons: qa('#dialog-actions button').map(b => b.textContent),
    dangerIsDeleteChat: !!dialogBtn('Delete chat') && dialogBtn('Delete chat').classList.contains('danger-btn'),
  };
  dialogBtn('Cancel').click();
  await waitFor(() => !q('#dialog-overlay').classList.contains('open'));
  await wait(200);
  result.cancel = {
    warn,
    stillListed: !!chatRow('t1'),
    serverHas: (await fetch('/api/chats/t1')).status === 200,
    trashCount: (await trashJson()).length,
  };

  // ── 2. Settings shows an empty Trash with the button disabled
  await openSettings();
  await waitFor(() => q('#trash-summary').textContent.startsWith('Trash is empty'));
  result.emptyState = {
    summary: q('#trash-summary').textContent,
    emptyDisabled: q('#trash-empty').disabled,
    listCount: q('#trash-list').children.length,
  };
  await closeSettings();

  // ── 3. Delete asks, then the chat leaves the list and waits in the Trash
  chatRow('t1').querySelector('.chat-item-act.del').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  const dlg2 = { title: q('#dialog-title').textContent, body: q('#dialog-body').textContent };
  dialogBtn('Delete chat').click();
  await waitFor(() => !chatRow('t1'));
  await wait(150);
  result.deleted = {
    warn: dlg2,
    goneFromList: !chatRow('t1'),
    t2StillThere: !!chatRow('t2'),
    serverChat: (await fetch('/api/chats/t1')).status,
    trash: (await trashJson()).map(i => ({ tid: i.tid, kind: i.kind, title: i.title })),
  };

  // ── 4. Settings lists it; Restore puts it right back
  await openSettings();
  await waitFor(() => !!q('.trash-item[data-tid="t1"]'));
  const row = q('.trash-item[data-tid="t1"]');
  result.listed = {
    summary: q('#trash-summary').textContent,
    name: (row.querySelector('.trash-name') || {}).textContent,
    meta: (row.querySelector('.trash-meta') || {}).textContent,
    buttons: [...row.querySelectorAll('button')].map(b => b.textContent.trim()),
    emptyEnabled: !q('#trash-empty').disabled,
  };
  row.querySelector('[data-act="restore"]').click();
  await waitFor(() => !q('.trash-item[data-tid="t1"]'));
  await waitFor(() => !!chatRow('t1'));
  await wait(200);
  result.restored = {
    summary: q('#trash-summary').textContent,
    backInList: !!chatRow('t1'),
    serverHas: (await fetch('/api/chats/t1')).status === 200,
    listCount: q('#trash-list').children.length,
    emptyDisabled: q('#trash-empty').disabled,
  };
  await closeSettings();

  // ── 5. Delete forever warns; Cancel keeps it, confirming removes it
  chatRow('t1').querySelector('.chat-item-act.del').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  dialogBtn('Delete chat').click();
  await waitFor(() => !chatRow('t1'));
  await openSettings();
  await waitFor(() => !!q('.trash-item[data-tid="t1"]'));
  q('.trash-item[data-tid="t1"] [data-act="purge"]').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  const pd = {
    title: q('#dialog-title').textContent,
    body: q('#dialog-body').textContent,
    buttons: qa('#dialog-actions button').map(b => b.textContent.trim()),
    dangerIsDeleteForever: !!dialogBtn('Delete forever') && dialogBtn('Delete forever').classList.contains('danger-btn'),
  };
  dialogBtn('Cancel').click();
  await waitFor(() => !q('#dialog-overlay').classList.contains('open'));
  await wait(200);
  const afterCancel = {
    stillListed: !!q('.trash-item[data-tid="t1"]'),
    trashCount: (await trashJson()).length,
  };
  q('.trash-item[data-tid="t1"] [data-act="purge"]').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  dialogBtn('Delete forever').click();
  await waitFor(() => !q('.trash-item[data-tid="t1"]'));
  await wait(250);
  result.purged = {
    confirm: pd,
    afterCancel,
    summary: q('#trash-summary').textContent,
    listCount: q('#trash-list').children.length,
    emptyDisabled: q('#trash-empty').disabled,
    serverTrash: (await trashJson()).length,
  };
  await closeSettings();

  // ── 6. Empty Trash warns once, then clears everything
  chatRow('t2').querySelector('.chat-item-act.del').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  dialogBtn('Delete chat').click();
  await waitFor(() => !chatRow('t2'));
  await openSettings();
  await waitFor(() => !!q('.trash-item[data-tid="t2"]'));
  q('#trash-empty').click();
  await waitFor(() => q('#dialog-overlay').classList.contains('open'));
  const ed = {
    title: q('#dialog-title').textContent,
    body: q('#dialog-body').textContent,
    buttons: qa('#dialog-actions button').map(b => b.textContent.trim()),
  };
  dialogBtn('Empty Trash').click();
  await waitFor(() => q('#trash-list').children.length === 0);
  await wait(250);
  result.emptied = {
    confirm: ed,
    summary: q('#trash-summary').textContent,
    listCount: q('#trash-list').children.length,
    emptyDisabled: q('#trash-empty').disabled,
    serverTrash: (await trashJson()).length,
    t2Server: (await fetch('/api/chats/t2')).status,
  };

  result.done = true;
  } catch (e) {
    result.error = String((e && e.stack) || e);
  }
})();
"""


def flush_trash_data():
    """The suite's own bits: no saved chat copies should be left after Empty."""
    base = os.path.join(DATA, "trash")
    files = []
    for dp, _, fn in os.walk(base):
        for f in fn:
            if f != "index.json":
                files.append(os.path.join(dp, f))
    return files


window = webview.create_window("trash page test", f"http://127.0.0.1:{PORT}/",
                               width=900, height=700, hidden=True)


def work():
    time.sleep(4)
    try:
        window.evaluate_js("1")
    except Exception as e:
        print("EVAL FAILED:", e, flush=True)
    window.evaluate_js(SCENARIO)
    deadline = time.time() + 40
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
        check("trash page scenario finished", False, "no result from the page")
    else:
        check("trash page scenario finished", got.get("done") is True, str(got.get("error") or got)[:400])
        check("the seeded chats are listed", (got.get("loaded") or {}).get("t1") is True
              and (got.get("loaded") or {}).get("t2") is True, str(got.get("loaded")))

        cancel = got.get("cancel") or {}
        warn = cancel.get("warn") or {}
        check("clicking the chat's delete button warns before deleting",
              "Delete" in (warn.get("title") or "") and "First to delete" in (warn.get("title") or "")
              and "Trash" in (warn.get("body") or "") and "Settings" in (warn.get("body") or ""),
              str(warn)[:240])
        check("the warning offers Cancel and a red Delete chat",
              "Cancel" in (warn.get("buttons") or []) and "Delete chat" in (warn.get("buttons") or [])
              and warn.get("dangerIsDeleteChat") is True, str(warn.get("buttons")))
        check("Cancel keeps the chat — on screen, on the server, out of the Trash",
              cancel.get("stillListed") is True and cancel.get("serverHas") is True
              and cancel.get("trashCount") == 0, str(cancel)[:240])

        empty = got.get("emptyState") or {}
        check("Settings shows an empty Trash and disables Empty Trash…",
              "Trash is empty" in (empty.get("summary") or "") and empty.get("emptyDisabled") is True
              and empty.get("listCount") == 0, str(empty))

        deleted = got.get("deleted") or {}
        check("confirming Delete takes the chat off the list and its server copy",
              deleted.get("goneFromList") is True and deleted.get("serverChat") == 404
              and deleted.get("t2StillThere") is True, str(deleted)[:240])
        check("the chat is in the Trash with its title",
              deleted.get("trash") == [{"tid": "t1", "kind": "chat", "title": "First to delete"}],
              str(deleted.get("trash")))

        listed = got.get("listed") or {}
        check("Settings → Trash lists it with its kind, mode and when it was deleted",
              listed.get("name") == "First to delete" and "chat · Casual" in (listed.get("meta") or "")
              and "deleted" in (listed.get("meta") or ""), str(listed)[:240])
        check("each Trash row has Restore and Delete forever",
              listed.get("buttons") == ["Restore", "Delete forever"], str(listed.get("buttons")))
        check("the summary counts it and Empty Trash… is enabled",
              "1 item in the Trash" in (listed.get("summary") or "") and listed.get("emptyEnabled") is True,
              str(listed.get("summary")))

        restored = got.get("restored") or {}
        check("Restore puts the chat back in the sidebar and on the server",
              restored.get("backInList") is True and restored.get("serverHas") is True,
              str(restored)[:240])
        check("the Trash empties and says it was restored",
              restored.get("listCount") == 0 and "Restored" in (restored.get("summary") or "")
              and "First to delete" in (restored.get("summary") or "") and restored.get("emptyDisabled") is True,
              str(restored)[:240])

        purged = got.get("purged") or {}
        pc = purged.get("confirm") or {}
        check("Delete forever warns that it cannot be undone",
              "forever" in (pc.get("title") or "").lower() and "First to delete" in (pc.get("title") or "")
              and "cannot be undone" in (pc.get("body") or "")
              and pc.get("dangerIsDeleteForever") is True, str(pc)[:260])
        check("the permanent-delete warning offers Cancel and Delete forever",
              "Cancel" in (pc.get("buttons") or []) and "Delete forever" in (pc.get("buttons") or []),
              str(pc.get("buttons")))
        check("Cancel at the permanent warning leaves the chat in the Trash",
              (purged.get("afterCancel") or {}).get("stillListed") is True
              and (purged.get("afterCancel") or {}).get("trashCount") == 1, str(purged.get("afterCancel")))
        check("confirming removes it from the Trash and the disk",
              purged.get("listCount") == 0 and purged.get("serverTrash") == 0
              and "Permanently deleted" in (purged.get("summary") or "")
              and "cannot be restored" in (purged.get("summary") or "")
              and purged.get("emptyDisabled") is True, str(purged)[:260])

        emptied = got.get("emptied") or {}
        ec = emptied.get("confirm") or {}
        check("Empty Trash warns that it cannot be undone and counts the items",
              "Empty the Trash" in (ec.get("title") or "") and "cannot be undone" in (ec.get("body") or "")
              and "All 1 item" in (ec.get("body") or ""), str(ec)[:260])
        check("confirming Empty Trash clears the list, the server and the saved copy",
              emptied.get("listCount") == 0 and emptied.get("serverTrash") == 0
              and emptied.get("t2Server") == 404 and emptied.get("emptyDisabled") is True
              and "Trash emptied" in (emptied.get("summary") or "")
              and "gone for good" in (emptied.get("summary") or ""), str(emptied)[:260])

        left = flush_trash_data()
        check("no saved chat copies remain on disk after the Trash is emptied", left == [], str(left))
    window.destroy()


threading.Thread(target=work, daemon=True).start()
webview.start(gui="cocoa")

server.shutdown()
shutil.rmtree(os.path.dirname(DATA), ignore_errors=True)
sys.exit(summary())
