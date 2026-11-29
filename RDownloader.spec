# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build definition for a single windowed executable."""

from pathlib import Path

import webview

PROJECT_ROOT = Path(SPECPATH)
WEBVIEW_HOOKS = Path(webview.__file__).resolve().parent / "__pyinstaller"

a = Analysis(
    [str(PROJECT_ROOT / "rdownloader.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=["webview", "webview.platforms.edgechromium"],
    hookspath=[str(WEBVIEW_HOOKS)],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="RDownloader",
    version=str(PROJECT_ROOT / "version_info.txt"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
