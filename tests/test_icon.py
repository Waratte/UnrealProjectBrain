"""App icon tests: assets/icon.png / assets/icon.ico + icon helpers.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_icon.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_icon.py
"""
import base64
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

from tools.decode_icon import decode_assets
from unreal_project_brain.icon import get_app_icon, get_icon_path

ASSETS = Path(__file__).resolve().parents[1] / "assets"
ICO_SIZES = {(16, 16), (32, 32), (48, 48), (256, 256)}


def test_icon_png_exists_and_is_512():
    p = ASSETS / "icon.png"
    assert p.is_file(), "assets/icon.png missing"
    with Image.open(p) as im:
        assert im.format == "PNG"
        assert im.size == (512, 512), im.size


def test_icon_png_has_transparent_corners():
    """The white background behind the icon is removed: the rounded
    tile's corners are fully transparent, the artwork itself opaque."""
    with Image.open(ASSETS / "icon.png") as im:
        assert im.mode == "RGBA", im.mode
        for corner in [(0, 0), (511, 0), (0, 511), (511, 511), (5, 5)]:
            assert im.getpixel(corner)[3] == 0, (corner, im.getpixel(corner))
        assert im.getpixel((256, 256))[3] == 255


def test_icon_ico_has_all_sizes():
    p = ASSETS / "icon.ico"
    assert p.is_file(), "assets/icon.ico missing"
    with Image.open(p) as im:
        assert im.format == "ICO"
        assert ICO_SIZES <= set(im.info["sizes"]), im.info["sizes"]


def test_icon_b64_matches_binary():
    """The base64 text form decodes to exactly the binary icon files."""
    for b64_name, bin_name in (("icon.png.b64", "icon.png"),
                               ("icon.ico.b64", "icon.ico")):
        b64_path = ASSETS / b64_name
        bin_path = ASSETS / bin_name
        assert b64_path.is_file(), f"assets/{b64_name} missing"
        assert bin_path.is_file(), f"assets/{bin_name} missing"
        assert base64.b64decode(b64_path.read_text().strip()) == bin_path.read_bytes()


def test_decode_icon_restores_binaries():
    """tools/decode_icon.py restores the binaries from only the .b64 files."""
    with tempfile.TemporaryDirectory() as tmp:
        assets_dir = Path(tmp) / "assets"
        assets_dir.mkdir()
        for name in ("icon.png.b64", "icon.ico.b64"):
            (assets_dir / name).write_text((ASSETS / name).read_text())
        written = decode_assets(assets_dir)
        assert {p.name for p in written} == {"icon.png", "icon.ico"}
        with Image.open(assets_dir / "icon.png") as im:
            assert im.format == "PNG" and im.size == (512, 512)
        with Image.open(assets_dir / "icon.ico") as im:
            assert im.format == "ICO"
            assert ICO_SIZES <= set(im.info["sizes"])


def test_get_icon_path_returns_existing_file():
    p = get_icon_path()
    assert p is not None, "get_icon_path() found no icon"
    assert Path(p).is_file(), p


def test_get_app_icon_is_not_null():
    # QIcon needs a QGuiApplication to load the pixmap; without one it
    # reports null even though the file is fine.
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication(sys.argv)
    icon = get_app_icon()
    assert icon is not None, "get_app_icon() returned None"
    assert not icon.isNull()


def test_mainwindow_has_icon_offscreen():
    from PySide6.QtWidgets import QApplication

    from unreal_project_brain.gui import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    db_path = str(Path(tempfile.mkdtemp()) / "icon.db")
    w = MainWindow(db_path)
    assert not w.windowIcon().isNull(), "MainWindow has no window icon"
    # NOTE: the QApplication-level icon is set in gui.main(), not by
    # MainWindow, so it is not asserted here.


def run():
    test_icon_png_exists_and_is_512()
    test_icon_png_has_transparent_corners()
    test_icon_ico_has_all_sizes()
    test_icon_b64_matches_binary()
    test_decode_icon_restores_binaries()
    test_get_icon_path_returns_existing_file()
    test_get_app_icon_is_not_null()
    test_mainwindow_has_icon_offscreen()
    print("Icon tests PASSED (icon.png 512x512 RGBA with transparent "
          "corners, icon.ico 16/32/48/256, b64 round-trip + decode_icon + "
          "get_icon_path() + MainWindow window icon OK)")


if __name__ == "__main__":
    run()
