# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-facing invariants: identity, licence texts, notices, SPDX headers.

These are the facts a release makes public. They are cheap to check and
embarrassing to get wrong: a version that disagrees with the plist, a notices
file that misses a bundled package, a source file with no licence header.
"""
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PROJECT, check, fresh_data, req, start_server, summary  # noqa: E402

PORT = 8898
fresh_data("lilchat-release")
server = start_server(PORT)


def text(path, default=""):
    try:
        with open(os.path.join(PROJECT, path), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def get(path):
    st, body, _ = req(PORT, "GET", path)
    return st, body


# One version string lives in proxy.py; the plist, the dmg name and /api/about
# are all checked against it, so a release bump touches that one line.
VERSION = re.search(r'DEFAULT_VERSION = "([^"]+)"', text("proxy.py")).group(1)


try:
    # One version string, everywhere: proxy.py is the source, the build and
    # release scripts default to it, and the bundle is checked further down.
    defaults = {
        "build_app.sh": re.search(r'VERSION="\$\{LILCHAT_VERSION:-(.+?)\}"', text("build_app.sh")),
        "release.sh": re.search(r'VERSION="\$\{LILCHAT_VERSION:-(.+?)\}"', text("release.sh")),
        "lilchat.spec": re.search(r'LILCHAT_VERSION", "(.+?)"\)', text("lilchat.spec")),
    }
    wrong = [f"{name}={m.group(1) if m else '?'}" for name, m in defaults.items()
             if not m or m.group(1) != VERSION]
    check(f"build_app.sh, release.sh and the spec default to the same version ({VERSION})",
          not wrong, ", ".join(wrong))

    # ── /api/about ───────────────────────────────────────────────────────
    st, body = get("/api/about")
    info = json.loads(body) if st == 200 else {}
    check("/api/about answers", st == 200, str(st))
    check(f"the version comes from the build ({VERSION})", info.get("version") == VERSION,
          str(info.get("version")))
    check("it names the licence", info.get("license") == "AGPL-3.0-or-later",
          str(info.get("license")))
    check("it names the source", info.get("source") == "https://github.com/nickmimic/lilchat",
          str(info.get("source")))
    check("it states arm64 and the minimum macOS",
          info.get("arch") == "arm64" and str(info.get("minMac", "")).startswith("11"),
          f"{info.get('arch')} / {info.get('minMac')}")
    search = info.get("search") or {}
    check("it reports the bundled engine when one is built",
          search == {} or bool(search.get("commit")) or "version" in search, str(search))

    # ── licence texts over HTTP ──────────────────────────────────────────
    st, license_text = get("/license")
    check("/license serves the AGPL", st == 200 and "GNU AFFERO GENERAL PUBLIC LICENSE" in license_text,
          str(st))
    check("the licence carries the copyright line",
          "Copyright (C) 2026 nickmimic" in license_text)
    st, notices = get("/third-party-notices")
    check("/third-party-notices serves the notices", st == 200 and len(notices) > 5000,
          str(st))
    check("the notices name the SearXNG commit and link",
          "41017942909eb759cf3f0ed820d7b8001582ef0a" in notices
          and "github.com/searxng/searxng/tree/" in notices)
    check("the notices say the engine is unmodified", "unmodified upstream code" in notices)
    check("the notices cover the app's own packages",
          all(name in notices for name in ("pywebview", "pyobjc-core", "pymupdf",
                                           "pyobjc-framework-Vision")))
    check("the notices state PyMuPDF's licence and source",
          "PyMuPDF" in notices and "AGPL-3.0-or-later" in notices
          and "github.com/pymupdf/PyMuPDF" in notices)
    check("the notices flag the licences worth a second look",
          "MPL-2.0" in notices and "PyInstaller exception" in notices)
    check("the notices carry the full licence text",
          notices.count("GNU AFFERO GENERAL PUBLIC LICENSE") >= 1 and "END OF TERMS AND CONDITIONS" in notices)

    # ── repo files ───────────────────────────────────────────────────────
    license_file = text("LICENSE")
    check("LICENSE holds the official AGPL text",
          "GNU AFFERO GENERAL PUBLIC LICENSE" in license_file
          and "Version 3, 19 November 2007" in license_file
          and len(license_file.splitlines()) > 600, str(len(license_file.splitlines())))

    # ── an SPDX header on every source file ──────────────────────────────
    sources = []
    for pat in ("*.py", "*.sh", "*.spec", "*.command", "tests/*.py", "chat.html"):
        sources += glob.glob(os.path.join(PROJECT, pat))
    missing = []
    for path in sources:
        name = os.path.basename(path)
        if name.startswith("."):
            continue
        head = text(name if os.sep not in path else os.path.relpath(path, PROJECT))[:400]
        if "SPDX-License-Identifier: AGPL-3.0-or-later" not in head:
            missing.append(name)
    check("every source file carries an SPDX header", not missing,
          ", ".join(sorted(missing))[:200])

    # ── the notices must name what is actually in the bundles ────────────
    def top_level(dirpath):
        names = set()
        for entry in sorted(os.listdir(dirpath)):
            if entry.startswith("_") or entry.endswith((".dylib", ".so", ".zip", ".json")):
                continue
            if entry.endswith(".dist-info"):
                names.add(entry.split("-")[0].lower())
            elif os.path.isdir(os.path.join(dirpath, entry)):
                names.add(entry.lower())
        return names

    def renamed_ok(name, haystack):
        # package directory name -> the name a licence list would use
        aliases = {
            "yaml": "pyyaml", "flask_babel": "flask-babel", "dateutil": "python-dateutil",
            "markdown_it": "markdown-it-py", "markupsafe": "markupsafe",
            "itsdangerous": "itsdangerous", "certifi": "certifi", "pydantic_core": "pydantic_core",
            "objc": "pyobjc-core", "webview": "pywebview", "typing_extensions": "typing_extensions",
        }
        key = aliases.get(name, name).lower().replace("_", "-")
        return key in haystack or name.lower() in haystack

    engine_dir = os.path.join(PROJECT, "dist", "searxng", "_internal")
    if os.path.isdir(engine_dir):
        haystack = notices.lower().replace("_", "-")
        missing_pkgs = [n for n in top_level(engine_dir) if not renamed_ok(n, haystack)]
        check("every package in the frozen engine is named in the notices",
              not missing_pkgs, ", ".join(sorted(missing_pkgs))[:200])

        with open(os.path.join(PROJECT, "dist", "searxng", "searxng_build.json")) as fh:
            build = json.load(fh)
        check("the engine's build record pins a commit",
              bool(re.fullmatch(r"[0-9a-f]{40}", build.get("commit", ""))), str(build.get("commit")))
        check("the engine records its licence", build.get("license") == "AGPL-3.0-or-later")
        check("the recorded commit is the one in the notices",
              build.get("commit") in notices, str(build.get("commit")))
        check("no pip or setuptools in the frozen engine",
              not os.path.isdir(os.path.join(engine_dir, "pip"))
              and not os.path.isdir(os.path.join(engine_dir, "setuptools")))
    else:
        print("      (no dist/searxng; bundle checks skipped)")

    app_resources = os.path.join(PROJECT, "dist", "lilchat.app", "Contents", "Resources")
    # Before a build, the bundle on disk is the previous one; checking its
    # identity would fail for the very change being built. build_app.sh runs
    # this suite again afterwards, when the bundle is current.
    bundle = os.path.join(PROJECT, "dist", "lilchat.app")
    stale = (not os.path.isdir(bundle)
             or os.path.getmtime(bundle) < os.path.getmtime(os.path.join(PROJECT, "lilchat.spec")))
    # A version bump: the bundle on disk is the previous release. In the
    # pre-build run (LILCHAT_PREBUILD=1, set by build_app.sh) it is expected to
    # carry the old number; the strict post-build run has no such excuse.
    if os.environ.get("LILCHAT_PREBUILD") == "1" and not stale:
        try:
            import plistlib
            with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as fh:
                stale = plistlib.load(fh).get("CFBundleShortVersionString") != VERSION
        except (OSError, ValueError):
            stale = True
    if stale:
        print("      (bundle is older than the spec or another version; bundle checks deferred to the build)")
    elif os.path.isdir(app_resources):
        check("the app ships its licence", os.path.isfile(os.path.join(app_resources, "LICENSE")))
        check("the app ships the notices",
              os.path.isfile(os.path.join(app_resources, "THIRD_PARTY_NOTICES.txt")))
        check("the app ships the frozen engine",
              os.path.isfile(os.path.join(app_resources, "searxng", "searxng")))
        with open(os.path.join(PROJECT, "dist", "lilchat.app", "Contents", "Info.plist"), "rb") as fh:
            import plistlib
            plist = plistlib.load(fh)
        check("the bundle id is the published one",
              plist.get("CFBundleIdentifier") == "com.nickmimic.lilchat",
              str(plist.get("CFBundleIdentifier")))
        check(f"the bundle carries version {VERSION}",
              plist.get("CFBundleShortVersionString") == VERSION
              and plist.get("CFBundleVersion") == VERSION,
              f"{plist.get('CFBundleShortVersionString')} / {plist.get('CFBundleVersion')}")
        check("the bundle states its minimum macOS",
              str(plist.get("LSMinimumSystemVersion", "")).startswith("11"),
              str(plist.get("LSMinimumSystemVersion")))
        check("the bundle is arm64 only", plist.get("LSArchitecturePriority") == ["arm64"])
        frameworks = os.path.join(PROJECT, "dist", "lilchat.app", "Contents", "Frameworks")
        fw_names = os.listdir(frameworks) if os.path.isdir(frameworks) else []
        check("the bundle carries PyMuPDF's engine (libmupdf.dylib)",
              "libmupdf.dylib" in fw_names and os.path.isdir(os.path.join(frameworks, "pymupdf")),
              str([n for n in fw_names if "mupdf" in n]))
        check("the bundle leaves out PyMuPDF's layout models (50 MB unused)",
              not os.path.exists(os.path.join(app_resources, "pymupdf", "layout")))
    else:
        print("      (no dist/lilchat.app; bundle checks skipped)")
finally:
    server.shutdown()

sys.exit(summary())
