# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Unreal Project Brain GUI (Part 1).
# Why this file exists: the v2 build scripts run bare
#   pyinstaller --windowed --name UnrealProjectBrain main_gui.py
# with no .spec and no hidden-imports. PySide6 is usually picked up by
# PyInstaller's hooks, but the app's own package modules and Qt plugins
# are not guaranteed on a clean Windows machine, so this spec pins them
# explicitly instead of leaving the first Windows build to chance.
#
# Build on Windows 10/11 from the extracted UnrealProjectBrain/ folder:
#   pyinstaller UnrealProjectBrain.spec
# Produces: dist\UnrealProjectBrain.exe (windowed, no console)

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

# collect_all('PySide6') pulls in Qt plugins, translations and binaries
# that a bare `pyinstaller main_gui.py` can miss on a clean machine.
tmp_ret = collect_all('PySide6')
datas = tmp_ret[0]
binaries = tmp_ret[1]
hiddenimports = tmp_ret[2]

# App icon: bundled so the frozen exe finds it via sys._MEIPASS
# (unreal_project_brain/icon.py), and used as the exe's own icon.
# Only files that actually exist are listed, so the spec also works
# from a checkout where the binaries were never decoded.
datas += [
    ('assets/' + _n, 'assets')
    for _n in ('icon.png', 'icon.ico', 'icon.png.b64', 'icon.ico.b64')
    if os.path.exists(os.path.join(_spec_dir, 'assets', _n))
]

a = Analysis(
    ['main_gui.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + [
        'unreal_project_brain',
        'unreal_project_brain.gui',
        'unreal_project_brain.canvas',
        'unreal_project_brain.db',
        'unreal_project_brain.minimap',
        'unreal_project_brain.models',
        'unreal_project_brain.theme',
        'unreal_project_brain.logging_setup',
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
    name='UnrealProjectBrain',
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
    icon='assets/icon.ico' if os.path.exists(os.path.join(_spec_dir, 'assets', 'icon.ico')) else None,
)
