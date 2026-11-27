"""Responsive layout tests: the GUI must adapt when the window resizes.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_responsive.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_responsive.py

Needs PySide6 + system OpenGL libs (libEGL); see tests/test_icon.py.
Resize handling is debounced (~150 ms), so tests wait ~400 ms after
each resize for the handler to run.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from unreal_project_brain.gui import MainWindow

WAIT_MS = 450  # debounce (150 ms) + layout time


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _window():
    _app()
    tmp = tempfile.mkdtemp()
    w = MainWindow(str(Path(tmp) / "responsive.db"))
    w.show()
    QTest.qWait(WAIT_MS)
    return w


def _resize(w, width, height):
    w.resize(width, height)
    QTest.qWait(WAIT_MS)


def test_viewport_grows_with_window():
    w = _window()
    try:
        sizes = []
        for width, height in ((800, 600), (1280, 800), (1600, 900)):
            _resize(w, width, height)
            vp = w.view.viewport().size()
            sizes.append((vp.width(), vp.height()))
        assert sizes[0][0] < sizes[1][0] < sizes[2][0], sizes
        assert sizes[0][1] < sizes[1][1] < sizes[2][1], sizes
    finally:
        w.close()


def test_graph_stays_visible_after_resize():
    w = _window()
    try:
        for width, height in ((800, 600), (1600, 900)):
            _resize(w, width, height)
            visible = w.view.mapToScene(w.view.viewport().rect()).boundingRect()
            content = w.scene.content_rect()
            assert visible.contains(content), (
                f"{width}x{height}: visible {visible} does not contain "
                f"content {content}")
    finally:
        w.close()


def test_window_icon_still_loads():
    w = _window()
    try:
        assert not w.windowIcon().isNull(), "MainWindow lost its window icon"
    finally:
        w.close()


def test_inspector_scrolls_at_small_height():
    w = _window()
    try:
        node = w.db.list_nodes()[0]
        w.select_node(node.id)
        assert not w.inspector_dock.isHidden()
        _resize(w, 800, 600)
        assert isinstance(w.inspector_scroll, QScrollArea)
        bar = w.inspector_scroll.verticalScrollBar()
        assert bar.maximum() > 0, (
            "inspector content fits without scrolling at 800x600 — "
            "expected it to overflow so the bottom buttons stay reachable")
    finally:
        w.close()


def test_toolbar_scrolls_at_narrow_width():
    w = _window()
    try:
        _resize(w, 800, 600)
        bar = w.toolbar_scroll.horizontalScrollBar()
        assert bar.maximum() > 0, (
            "toolbar fits at 800 px wide — expected the row to overflow "
            "into its horizontal scroll area")
    finally:
        w.close()


def test_board_columns_keep_min_width():
    w = _window()
    try:
        w.set_view("board")
        _resize(w, 800, 600)
        bar = w.board_scroll.horizontalScrollBar()
        assert bar.maximum() > 0, (
            "board fits at 800 px wide — expected the 5 columns to "
            "overflow into horizontal scroll instead of crushing")
        for lst in w.board_lists.values():
            assert lst.parentWidget().minimumWidth() >= 150
    finally:
        w.close()


def test_rapid_resizes_do_not_crash():
    w = _window()
    try:
        for width, height in ((1600, 900), (800, 600), (1024, 768),
                              (800, 600), (1600, 900), (800, 600)):
            w.resize(width, height)
            QTest.qWait(60)  # faster than the debounce — timer restarts
        QTest.qWait(WAIT_MS)
        assert len(w.scene.items()) > 0
        assert w.view.viewport().width() > 0
    finally:
        w.close()


def test_manual_zoom_survives_resize():
    w = _window()
    try:
        _resize(w, 1280, 800)
        w._zoom(0.8)  # manual zoom leaves fit mode
        assert not w._fit_mode
        before = w.view.transform().m11()
        _resize(w, 1600, 900)
        after = w.view.transform().m11()
        assert abs(before - after) < 1e-6, f"resize yanked manual zoom: {before} -> {after}"
    finally:
        w.close()


def test_minimap_scales_with_viewport():
    w = _window()
    try:
        _resize(w, 800, 600)
        small = w.minimap.width()
        _resize(w, 1600, 900)
        large = w.minimap.width()
        assert small < large, f"minimap did not grow: {small} -> {large}"
        assert 120 <= small <= 220 and 120 <= large <= 220
    finally:
        w.close()


def test_docks_shrink_proportionally():
    w = _window()
    try:
        _resize(w, 1600, 900)
        wide = w.left_dock.width()
        _resize(w, 800, 600)
        narrow = w.left_dock.width()
        assert narrow < wide, f"left dock did not shrink: {wide} -> {narrow}"
        assert 220 <= narrow <= 340
    finally:
        w.close()


def run():
    test_viewport_grows_with_window()
    test_graph_stays_visible_after_resize()
    test_window_icon_still_loads()
    test_inspector_scrolls_at_small_height()
    test_toolbar_scrolls_at_narrow_width()
    test_board_columns_keep_min_width()
    test_rapid_resizes_do_not_crash()
    test_manual_zoom_survives_resize()
    test_minimap_scales_with_viewport()
    test_docks_shrink_proportionally()
    print("Responsive tests PASSED (viewport grows with window, graph stays "
          "visible, inspector/toolbar/board scroll, rapid resizes safe, "
          "manual zoom kept, minimap + docks scale)")


if __name__ == "__main__":
    run()
