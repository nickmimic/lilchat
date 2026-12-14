# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Second PyInstaller target: the SearXNG that ships inside lilchat.app.

Unmodified upstream SearXNG, frozen at a pinned commit (SEARXNG_SRC, recorded
in searxng_build.json). The `searx` package is shipped as files next to the
executable — it computes its own template, static and data paths from its
package directory, so freezing the modules into an archive would break them.

Build it with ./build_searxng.sh, which pins the source and writes the
version/commit file this bundle reports in Settings -> About.
"""
import os
import sys

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

SRC = os.environ.get("SEARXNG_SRC", os.path.expanduser("~/searxng/src"))

if not os.path.isdir(os.path.join(SRC, "searx")):
    raise SystemExit(f"no SearXNG source at {SRC} (set SEARXNG_SRC)")

# SearXNG's own modules are data (see above), so PyInstaller cannot discover
# what they import: list the third-party trees explicitly.
DEPS = [
    "flask", "werkzeug", "jinja2", "markupsafe", "yaml", "lxml", "babel",
    "flask_babel", "dateutil", "isodate", "curl_cffi", "msgspec", "valkey",
    "whitenoise", "markdown_it", "typer", "pygments", "certifi", "blinker",
    "click", "itsdangerous",
]
hiddenimports = []
for dep in DEPS:
    hiddenimports += collect_submodules(dep)

binaries = []
for dep in ("curl_cffi", "lxml", "msgspec"):
    binaries += collect_dynamic_libs(dep)

# The whole package, verbatim: .py sources, engines, plugins, templates,
# static assets, translations and the default settings.yml.
datas = [(os.path.join(SRC, "searx"), "searx")]

a = Analysis(
    ["searx_entry.py"],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Nothing to install at run time, and no test suites in the bundle.
    excludes=[
        "tkinter", "pydoc_data", "test", "unittest",
        "pip", "wheel", "pytest", "black", "pylint", "mypy", "flake8", "sphinx",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="searxng",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,                   # it is a server; lilchat pipes its log
    argv_emulation=False,
    target_arch="arm64",
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="searxng",
)
