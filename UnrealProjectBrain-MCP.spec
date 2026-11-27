# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Unreal Project Brain MCP server (Part 2).
# Why this file exists: the v2 build scripts run bare
#   pyinstaller --console --name UnrealProjectBrain-MCP mcp_server.py
# with no .spec and no hidden-imports. The server's risky imports are
# exactly the kind PyInstaller's static analysis misses or half-misses:
#   - `from fastmcp import FastMCP`, with a fallback
#     `from mcp.server.fastmcp import FastMCP` (mcp_server.py, lazy import)
#   - `import uvicorn` for the HTTP/SSE transport (lazy import)
#   - fastmcp / mcp load transports and plugins dynamically at runtime
# A bare build may therefore start in stdio mode and still fail the
# moment HTTP mode is used, or fail outright on a clean Windows machine.
# This spec collects those packages whole instead of hoping the
# analysis finds every dynamic import.
#
# Build on Windows 10/11 from the extracted UnrealProjectBrain/ folder:
#   pyinstaller UnrealProjectBrain-MCP.spec
# Produces: dist\UnrealProjectBrain-MCP.exe (console, stdio by default)

from PyInstaller.utils.hooks import collect_all

import base64
import os

# Decode the icon binaries from their base64 text form if they are
# absent (a fresh checkout only has assets/icon.png.b64 / .ico.b64).
# tools/decode_icon.py does the same thing for the build scripts.
_spec_dir = os.path.dirname(os.path.abspath(SPECPATH)) if 'SPECPATH' in globals() else os.getcwd()
for _name in ("icon.png", "icon.ico"):
    _p = os.path.join(_spec_dir, "assets", _name)
    _b = _p + ".b64"
    if not os.path.exists(_p) and os.path.exists(_b):
        try:
            with open(_b) as _f, open(_p, "wb") as _o:
                _o.write(base64.b64decode(_f.read()))
        except Exception:
            pass

block_cipher = None

datas = []
binaries = []
hiddenimports = []

# App icon files, bundled so the frozen exe finds them via sys._MEIPASS
# (unreal_project_brain/icon.py). Only files that actually exist are
# listed, so the spec also works from a checkout where the binaries
# were never decoded. The MCP exe itself also gets the icon, so the
# file shows it in Explorer like the GUI exe does.
datas += [
    ('assets/' + _n, 'assets')
    for _n in ('icon.png', 'icon.ico', 'icon.png.b64', 'icon.ico.b64')
    if os.path.exists(os.path.join(_spec_dir, 'assets', _n))
]

# Collect each runtime dependency whole: data files, binaries and
# hidden imports, including the dynamically loaded submodules.
for _pkg in ('fastmcp', 'mcp', 'uvicorn', 'starlette', 'anyio', 'pydantic'):
    _tmp = collect_all(_pkg)
    datas += _tmp[0]
    binaries += _tmp[1]
    hiddenimports += _tmp[2]

a = Analysis(
    ['mcp_server.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + [
        'unreal_project_brain',
        'unreal_project_brain.db',
        'unreal_project_brain.mcp_server',
        'unreal_project_brain.models',
        'unreal_project_brain.logging_setup',
        # The two FastMCP import paths used by the server (main + fallback).
        'fastmcp',
        'mcp.server.fastmcp',
        # HTTP/SSE transport, imported lazily inside the server.
        'uvicorn',
        'uvicorn.lifespan',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'starlette',
        'anyio',
        'anyio._backends._asyncio',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='UnrealProjectBrain-MCP',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico' if os.path.exists(os.path.join(_spec_dir, 'assets', 'icon.ico')) else None,
)
