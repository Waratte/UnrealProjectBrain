"""Free 2D canvas panning tests: holding the middle mouse button (or
Space+drag) must pan the canvas in BOTH x and y — up, down, left,
right, diagonal — at any zoom, in both views, without moving nodes
or creating edges, and the minimap viewport rectangle must follow.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_pan.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_pan.py

Root cause this guards: middle-drag panning was implemented with
scrollbar setValue(), and scrollbar ranges are (scene size - viewport
size). The scene rect was only 160/120 px larger than the content,
so the vertical range was ZERO whenever the content was shorter than
the viewport (the seed project is wide but short) — a vertical
middle-drag had nowhere to go, and the user could only pan in X.
The scene rect now carries viewport-sized margins on every side
(GraphScene._pan_margins / _update_scene_rect), refreshed on
refresh, node move, resize, zoom and fit, so both ranges are
non-zero at any zoom. Space+drag had the same scrollbar root cause,
plus a second one of its own: it used Qt's ScrollHandDrag mode, in
which a press on a node still reaches the scene — selecting the node
(popping the Inspector and shrinking the viewport) and grabbing it,
so the drag panned nothing. Space+drag is now handled manually in
GraphView, exactly like middle-drag: the press never reaches the
scene, so it pans from anywhere, even on top of a node.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsView

from unreal_project_brain.gui import MainWindow

WAIT_MS = 450  # resize debounce (150 ms) + layout time


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _window():
    _app()
    tmp = tempfile.mkdtemp()
    w = MainWindow(str(Path(tmp) / "pan.db"))
    w.show()
    QTest.qWait(WAIT_MS)
    return w


def _centre(w):
    view = w.view
    return view.mapToScene(view.viewport().rect().center())


def _mid_drag(w, dx, dy, start=None):
    """Simulate a middle-mouse drag by (dx, dy) view pixels."""
    view = w.view
    start = start or view.viewport().rect().center()
    QTest.mousePress(view.viewport(), Qt.MiddleButton, Qt.NoModifier, start)
    for i in range(1, 6):
        QTest.mouseMove(view.viewport(),
                        start + QPoint((dx * i) // 5, (dy * i) // 5))
    QTest.mouseRelease(view.viewport(), Qt.MiddleButton, Qt.NoModifier,
                       start + QPoint(dx, dy))
    QTest.qWait(100)


def _space_drag(w, dx, dy, start=None):
    """Simulate a Space+drag by (dx, dy) view pixels."""
    view = w.view
    start = start or view.viewport().rect().center()
    QTest.keyPress(view, Qt.Key_Space)
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    for i in range(1, 6):
        QTest.mouseMove(view.viewport(),
                        start + QPoint((dx * i) // 5, (dy * i) // 5))
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                       start + QPoint(dx, dy))
    QTest.keyRelease(view, Qt.Key_Space)
    QTest.qWait(100)


def _minimap_vp_rect(w):
    view = w.view
    scene_vp = view.mapToScene(view.viewport().rect()).boundingRect()
    return w.minimap.widget_rect_for_scene_rect(scene_vp)


def _at_100(w):
    w._zoom_100()
    QTest.qWait(100)


# -- middle-drag --------------------------------------------------------------

def test_mid_drag_diagonal_pans_both_axes_at_100():
    w = _window()
    try:
        _at_100(w)
        c0 = _centre(w)
        _mid_drag(w, 100, 80)
        c1 = _centre(w)
        # Grab-and-drag: dragging down/right moves the content with the
        # cursor, so the visible centre moves up/left by the same amount.
        assert abs((c1.x() - c0.x()) - (-100)) < 5, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-80)) < 5, (c0, c1)
    finally:
        w.close()


def test_mid_drag_vertical_moves_only_y():
    w = _window()
    try:
        _at_100(w)
        c0 = _centre(w)
        _mid_drag(w, 0, 120)
        c1 = _centre(w)
        assert abs(c1.x() - c0.x()) < 2, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-120)) < 5, (c0, c1)
    finally:
        w.close()


def test_mid_drag_horizontal_moves_only_x():
    w = _window()
    try:
        _at_100(w)
        c0 = _centre(w)
        _mid_drag(w, 120, 0)
        c1 = _centre(w)
        assert abs((c1.x() - c0.x()) - (-120)) < 5, (c0, c1)
        assert abs(c1.y() - c0.y()) < 2, (c0, c1)
    finally:
        w.close()


def test_mid_drag_at_fit_zoom():
    """The fitted state used to have a ZERO range in both axes."""
    w = _window()
    try:
        assert w.view.horizontalScrollBar().maximum() > 0
        assert w.view.verticalScrollBar().maximum() > 0
        c0 = _centre(w)
        _mid_drag(w, 100, 80)
        c1 = _centre(w)
        assert c1.x() - c0.x() < -20, (c0, c1)
        assert c1.y() - c0.y() < -20, (c0, c1)
    finally:
        w.close()


def test_mid_drag_in_mindmap():
    w = _window()
    try:
        w.set_view("mindmap")
        QTest.qWait(300)
        _at_100(w)
        c0 = _centre(w)
        _mid_drag(w, 100, 80)
        c1 = _centre(w)
        assert abs((c1.x() - c0.x()) - (-100)) < 5, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-80)) < 5, (c0, c1)
    finally:
        w.close()


def test_mid_drag_zoomed_out():
    w = _window()
    try:
        _at_100(w)
        w._zoom(0.5)
        QTest.qWait(100)
        c0 = _centre(w)
        _mid_drag(w, 100, 80)
        c1 = _centre(w)
        # At 0.5x, 100 view px = 200 scene units.
        assert abs((c1.x() - c0.x()) - (-200)) < 10, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-160)) < 10, (c0, c1)
    finally:
        w.close()


def test_mid_drag_after_resize():
    w = _window()
    try:
        w.resize(900, 650)
        QTest.qWait(WAIT_MS)
        _at_100(w)
        assert w.view.verticalScrollBar().maximum() > 0
        c0 = _centre(w)
        _mid_drag(w, 0, 120)
        c1 = _centre(w)
        assert abs(c1.x() - c0.x()) < 2
        assert abs((c1.y() - c0.y()) - (-120)) < 5, (c0, c1)
    finally:
        w.close()


# -- space+drag (same root cause) ----------------------------------------------

def test_space_drag_pans_both_axes():
    w = _window()
    try:
        _at_100(w)
        c0 = _centre(w)
        _space_drag(w, 100, 80)
        c1 = _centre(w)
        assert abs((c1.x() - c0.x()) - (-100)) < 5, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-80)) < 5, (c0, c1)
    finally:
        w.close()


def test_space_drag_vertical_moves_only_y():
    w = _window()
    try:
        _at_100(w)
        c0 = _centre(w)
        _space_drag(w, 0, 120)
        c1 = _centre(w)
        assert abs(c1.x() - c0.x()) < 2, (c0, c1)
        assert abs((c1.y() - c0.y()) - (-120)) < 5, (c0, c1)
    finally:
        w.close()


# -- pan must not disturb anything else --------------------------------------

def test_mid_drag_moves_no_nodes_and_no_edges():
    w = _window()
    try:
        _at_100(w)
        before = {nid: (it.scenePos().x(), it.scenePos().y())
                  for nid, it in w.scene.node_items.items()}
        edges_before = len(w.scene.edge_items)
        # Start in an empty corner so no item is under the cursor.
        _mid_drag(w, 100, 80, start=QPoint(60, 60))
        after = {nid: (it.scenePos().x(), it.scenePos().y())
                 for nid, it in w.scene.node_items.items()}
        assert after == before
        assert len(w.scene.edge_items) == edges_before
        assert w.view.dragMode() == QGraphicsView.RubberBandDrag
        assert not w.view._mid_pan
    finally:
        w.close()


def test_pan_clamped_to_content():
    """Huge repeated drags must not leave the view lost in empty void.

    The clamp stops the pan with the content exactly at the viewport
    edge (one viewport of slack), so the visible rect may only touch
    the content rect, not overlap it — assert it is at most 2 px away.
    """
    w = _window()
    try:
        _at_100(w)
        for _ in range(5):
            _mid_drag(w, 400, 300)
        visible = w.view.mapToScene(w.view.viewport().rect()).boundingRect()
        near = w.scene.content_rect().adjusted(-2, -2, 2, 2)
        assert visible.intersects(near), visible
        # And the view itself never leaves the scene bounds.
        assert w.scene.sceneRect().contains(_centre(w)), _centre(w)
    finally:
        w.close()


def test_minimap_updates_during_pan():
    w = _window()
    try:
        _at_100(w)
        r0 = _minimap_vp_rect(w)
        _mid_drag(w, 100, 80)
        r1 = _minimap_vp_rect(w)
        assert r1.x() < r0.x() - 0.5, (r0, r1)
        assert r1.y() < r0.y() - 0.5, (r0, r1)
    finally:
        w.close()


def run():
    test_mid_drag_diagonal_pans_both_axes_at_100()
    test_mid_drag_vertical_moves_only_y()
    test_mid_drag_horizontal_moves_only_x()
    test_mid_drag_at_fit_zoom()
    test_mid_drag_in_mindmap()
    test_mid_drag_zoomed_out()
    test_mid_drag_after_resize()
    test_space_drag_pans_both_axes()
    test_space_drag_vertical_moves_only_y()
    test_mid_drag_moves_no_nodes_and_no_edges()
    test_pan_clamped_to_content()
    test_minimap_updates_during_pan()
    print("Pan tests PASSED (middle-drag and Space+drag pan freely in "
          "both axes at any zoom, both views, nodes/edges untouched, "
          "minimap follows, pan clamped to content)")


if __name__ == "__main__":
    run()
