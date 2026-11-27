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

block_cipher = None

# collect_all('PySide6') pulls in Qt plugins, translations and binaries
# that a bare `pyinstaller main_gui.py` can miss on a clean machine.
tmp_ret = collect_all('PySide6')
datas = tmp_ret[0]
binaries = tmp_ret[1]
hiddenimports = tmp_ret[2]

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
)
