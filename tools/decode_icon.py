"""Restore the binary app icon files from their base64 text form.

The icon binaries (assets/icon.png, assets/icon.ico) are stored in the
repo as base64 text (assets/icon.png.b64, assets/icon.ico.b64) so a
fresh checkout always has the icon in text form. Run this before a
PyInstaller build (the build scripts and both .spec files do it
automatically) to write the real icon files into assets/.

Usage (from the repo root):
    python tools/decode_icon.py [--force]
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

PAIRS = (("icon.png.b64", "icon.png"), ("icon.ico.b64", "icon.ico"))


def decode_assets(assets_dir: Path, force: bool = False) -> list[Path]:
    """Decode any .b64 icon files in assets_dir; return files written."""
    written: list[Path] = []
    for b64_name, out_name in PAIRS:
        src = assets_dir / b64_name
        dst = assets_dir / out_name
        if not src.is_file():
            continue
        if dst.is_file() and not force:
            continue
        dst.write_bytes(base64.b64decode(src.read_text().strip()))
        written.append(dst)
    return written


def main(argv: list[str] | None = None) -> int:
    force = "--force" in (argv or sys.argv[1:])
    assets_dir = Path(__file__).resolve().parents[1] / "assets"
    written = decode_assets(assets_dir, force=force)
    for path in written:
        print(f"decoded {path}")
    if not written:
        print("icon files already present, nothing to decode")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
