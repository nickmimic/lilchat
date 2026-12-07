# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build definition for lilchat.app.

PyInstaller over py2app here: pywebview + PyObjC is a large dependency graph,
and PyInstaller's onedir bundle keeps every frame, .dylib and ObjC framework
visible inside the bundle, which makes inside-out signing in Phase 4
straightforward. It also needs no setup.py or build-phase magic.

Bundle id is a placeholder: override with LILCHAT_BUNDLE_ID.
"""
import os

BUNDLE_ID = os.environ.get("LILCHAT_BUNDLE_ID", "com.example.lilchat")

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[("chat.html", ".")],
    hiddenimports=["webview.platforms.cocoa"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # lilchat has no GUI toolkit of its own; WKWebView comes from pyobjc.
    excludes=["tkinter", "pydoc_data", "test", "unittest", "distutils"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="lilchat",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,                  # windowed: no Terminal window
    disable_windowed_traceback=False,
    argv_emulation=False,           # no Apple Event file-open handling needed
    target_arch="arm64",            # Apple Silicon only, as specified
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
    name="lilchat",
)

app = BUNDLE(
    coll,
    name="lilchat.app",
    icon=None,
    bundle_identifier=BUNDLE_ID,
    info_plist={
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        # Shown by macOS when the app accepts LAN connections.
        "NSLocalNetworkUsageDescription":
            "lilchat serves its chat interface to other devices on your local network.",
        "LSApplicationCategoryType": "public.app-category.productivity",
    },
)
