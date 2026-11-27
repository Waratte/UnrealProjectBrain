"""App icon helpers — assets/icon.png / assets/icon.ico.

The icon is the violet brain-of-connected-nodes artwork on dark navy
(assets/icon.png, 512x512, converted from assets/icon-source.webp).
The white background behind it is removed: the rounded tile's corners
are transparent, so the icon blends into any background.
The GUI window and the Windows .exe use it.

The binary icon files are also stored as base64 text
(assets/icon.png.b64, assets/icon.ico.b64) so a fresh checkout always
has the icon in text form. get_icon_path() prefers the real binary
file and decodes the .b64 form to a temp cache only when the binary
is missing; tools/decode_icon.py restores the binaries for builds.

Everything here is failure-safe: a missing icon file, or Qt being
unavailable, must never stop the app from starting, so get_app_icon()
returns None instead of raising.
"""
from __future__ import annotations

import base64
import sys
import tempfile
from pathlib import Path

ICON_PNG_NAME = "icon.png"
ICON_ICO_NAME = "icon.ico"
ICON_PNG_B64_NAME = "icon.png.b64"
ICON_ICO_B64_NAME = "icon.ico.b64"


def _candidate_dirs():
    """Directories that may hold the assets/ folder, in priority order."""
    # Frozen PyInstaller build: bundled data is extracted to _MEIPASS.
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        yield Path(meipass)
    # Frozen exe without _MEIPASS data, or a dev checkout next to the exe:
    # look next to the executable / interpreter.
    yield Path(sys.executable).resolve().parent
    # Dev checkout: assets/ lives at the repo root, next to the package.
    yield Path(__file__).resolve().parents[1]
    # Package-relative fallback (assets/ bundled inside the package dir).
    yield Path(__file__).resolve().parent


def _decode_b64_to_cache(b64_path: Path, name: str) -> Path | None:
    """Decode a base64 icon file to a temp cache file and return its path."""
    try:
        data = base64.b64decode(b64_path.read_text().strip())
        cache = Path(tempfile.gettempdir()) / "unreal_project_brain" / name
        cache.parent.mkdir(parents=True, exist_ok=True)
        if not cache.is_file() or cache.stat().st_size != len(data):
            cache.write_bytes(data)
        return cache
    except Exception:
        return None


def get_icon_path(name: str = ICON_PNG_NAME) -> Path | None:
    """Absolute path of the app icon file, or None if it cannot be found.

    Prefers the real binary (assets/icon.png); if only the base64 text
    form (assets/icon.png.b64) is present, decodes it to a temp cache.
    """
    for base in _candidate_dirs():
        candidate = base / "assets" / name
        if candidate.is_file():
            return candidate
    for base in _candidate_dirs():
        b64_path = base / "assets" / (name + ".b64")
        if b64_path.is_file():
            decoded = _decode_b64_to_cache(b64_path, name)
            if decoded is not None:
                return decoded
    return None


def get_app_icon():
    """QIcon for the app icon, or None if Qt or the file is unavailable.

    Imported lazily so non-GUI code (MCP server, tests) never needs Qt.
    """
    path = get_icon_path()
    if path is None:
        return None
    try:
        from PySide6.QtGui import QIcon

        icon = QIcon(str(path))
        return icon if not icon.isNull() else None
    except Exception:
        return None
