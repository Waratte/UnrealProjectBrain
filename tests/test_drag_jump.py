"""Node-drag jump regression tests: a drag must never teleport the node.

Root causes this guards (all reproduced with scripted QTest drags
before the fix, see the probes in the fix report):
1. Refit mid-drag: pressing a node shows the Inspector, which resizes
   the view; the debounced 150 ms resize handler re-fit the graph
   while the mouse was still down, changing the view transform under
   the cursor. Measured jumps: +437 px on an Inspector-open drag,
   +2975 px on a window-resize drag.
2. Watcher reload mid-drag: a drag commit writes the DB but did not
   update the external-change signature, so the 2 s watcher mistook
   the app's own write for an AI edit and reloaded — refresh()
   clear()s the scene, deleting the item being dragged. The drag
   died and the node snapped back to its last saved position
   (about half the drag, or all the way back to the start).
3. Plain refresh()/reload mid-drag has the same effect as (2).

The fix: a node drag is tracked (GraphScene.is_drag_active());
scene.refresh() is deferred while a drag is active and flushed on
release; MainWindow defers refits and reloads until the drag ends;
drag commits record the DB signature so the watcher ignores them.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_drag_jump.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_drag_jump.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from unreal_project_brain.gui import MainWindow

WAIT_MS = 450  # resize debounce (150 ms) + layout time
TOL = 6  # px tolerance on the dragged distance (scene units)


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _window(mode="graph"):
    _app()
    tmp = tempfile.mkdtemp()
    path = str(Path(tmp) / "drag_jump.db")
    w = MainWindow(path)
    w.show()
    QTest.qWait(WAIT_MS)
    if mode != "graph":
        w.set_view(mode)
        QTest.qWait(300)
    return w, path


def _item(w, name):
    return w.scene.node_items[w.db.get_node_by_name(name).id]


def _drag_node(w, item, dx, dy, steps=10, mid=None, mid_at_step=5, step_wait=0):
    """Simulate a real mouse drag of a node item by (dx, dy) view pixels.

    mid(w, item) is called at mid_at_step while the button is held.
    Returns measurements; the item is re-fetched by id afterwards,
    because a mid-drag refresh/reload may have replaced it.
    """
    view = w.view
    nid = item.node_id
    x0, y0 = item.scenePos().x(), item.scenePos().y()
    scale0 = view.transform().m11()
    start = view.mapFromScene(item.scenePos() + QPointF(110, 44))
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    QTest.qWait(20)
    replaced = False
    for i in range(1, steps + 1):
        QTest.mouseMove(view.viewport(),
                        start + QPoint((dx * i) // 10, (dy * i) // 10))
        if step_wait:
            QTest.qWait(step_wait)
        if mid is not None and i == mid_at_step:
            mid(w, item)
            fresh = w.scene.node_items.get(nid)
            if fresh is not item:
                replaced = True
                item = fresh
    end_vp = start + QPoint(dx, dy)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end_vp)
    QTest.qWait(350)
    w.scene.commit_pending_moves()
    QTest.qWait(100)
    item = w.scene.node_items.get(nid)
    if item is None:
        raise AssertionError("dragged node vanished from the scene")
    x1, y1 = item.scenePos().x(), item.scenePos().y()
    under = view.mapToScene(end_vp)
    off = under - QPointF(x1 + 110, y1 + 44)
    return {
        "moved": (round(x1 - x0, 1), round(y1 - y0, 1)),
        "expected": (round(dx / scale0, 1), round(dy / scale0, 1)),
        "cursor_err": (round(off.x(), 1), round(off.y(), 1)),
        "scale0": scale0,
        "scale1": view.transform().m11(),
        "replaced": replaced or item is not w.scene.node_items.get(nid),
        "item": item,
    }


def _assert_drag_exact(r, label):
    ex, ey = r["expected"]
    mx, my = r["moved"]
    assert not r["replaced"], f"{label}: node item was replaced mid-drag"
    assert abs(mx - ex) <= TOL and abs(my - ey) <= TOL, \
        f"{label}: node jumped: moved={r['moved']} expected~{r['expected']}"


# -- refit mid-drag (root cause 1) --------------------------------------------

def test_drag_with_inspector_hidden_and_fit_on_is_exact():
    """Pressing a node shows the Inspector and resizes the view; the
    debounced refit used to fire mid-drag and fling the node +437 px.
    The refit must wait until the mouse is released (and still run)."""
    w, _path = _window()
    try:
        assert w._fit_mode is True
        assert w.inspector_dock.isHidden()
        item = _item(w, "BP_MainMenuGameMode")
        r = _drag_node(w, item, 60, 80, steps=10, step_wait=40)
        _assert_drag_exact(r, "inspector-hidden fit-on drag")
        # The deferred refit still ran after the release: the narrower
        # viewport (Inspector now shown) fits at a smaller scale.
        assert r["scale1"] < 0.95, f"deferred refit never ran: {r['scale1']}"
        assert w._refit_pending is False
    finally:
        w.close()


def test_window_resize_mid_drag_does_not_jump():
    """A window resize mid-drag used to refit mid-drag and fling the
    node +2975 px. The drag must stay exact at the pre-resize scale."""
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)

        def mid_resize(w, _it):
            w.resize(900, 650)
            QTest.qWait(300)

        r = _drag_node(w, item, 60, 80, steps=10, step_wait=40, mid=mid_resize)
        _assert_drag_exact(r, "window-resize drag")
        # And the refit did run after the release (smaller window).
        assert r["scale1"] < r["scale0"], (r["scale0"], r["scale1"])
    finally:
        w.close()


# -- watcher reload mid-drag (root cause 2) -----------------------------------

def test_drag_pause_then_watcher_check_does_not_jump():
    """A pause mid-drag commits the position to the DB; the 2 s watcher
    used to mistake that own write for an external edit and reload,
    killing the drag at about half its distance."""
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)

        def mid_watcher(w, _it):
            QTest.qWait(350)  # let the 200 ms commit timer write the DB
            w.check_external_db_change()  # the watcher's tick, mid-drag

        r = _drag_node(w, item, 60, 80, mid=mid_watcher)
        _assert_drag_exact(r, "pause+watcher drag")
        assert abs(r["cursor_err"][0]) <= TOL and abs(r["cursor_err"][1]) <= TOL, \
            f"node is not under the cursor after the drag: {r['cursor_err']}"
    finally:
        w.close()


def test_mindmap_pause_then_watcher_check_does_not_jump():
    w, _path = _window("mindmap")
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)

        def mid_watcher(w, _it):
            QTest.qWait(350)
            w.check_external_db_change()

        r = _drag_node(w, item, 50, 70, mid=mid_watcher)
        _assert_drag_exact(r, "mindmap pause+watcher drag")
    finally:
        w.close()


def test_no_spurious_reload_after_drag_commit():
    """After a drag commit, the watcher must see the DB as unchanged:
    the commit is our own write, not an external edit."""
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)
        _drag_node(w, item, 60, 80)
        before = w.scene.node_items[item.node_id]
        x, y = before.scenePos().x(), before.scenePos().y()
        w.check_external_db_change()
        QTest.qWait(100)
        after = w.scene.node_items.get(item.node_id)
        assert after is before, "watcher reloaded on our own drag commit"
        assert abs(after.scenePos().x() - x) < 1
        assert abs(after.scenePos().y() - y) < 1
    finally:
        w.close()


# -- plain refresh / reload mid-drag (root cause 3) ---------------------------

def test_refresh_mid_drag_is_deferred():
    """scene.refresh() mid-drag used to delete the item under the
    cursor and snap the node back to its pre-drag position (0 px
    moved). The refresh must wait until the release."""
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)
        seen = {}

        def mid_refresh(w, it):
            w.scene.refresh()
            seen["same_object"] = w.scene.node_items.get(it.node_id) is it

        r = _drag_node(w, item, 60, 80, mid=mid_refresh)
        assert seen.get("same_object") is True, "refresh() deleted the dragged item"
        _assert_drag_exact(r, "refresh-mid-drag")
        assert abs(r["cursor_err"][0]) <= TOL and abs(r["cursor_err"][1]) <= TOL
    finally:
        w.close()


def test_reload_mid_drag_is_deferred():
    """Same as above for a full _reload_from_disk() mid-drag."""
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        w.select_node(item.node_id)
        QTest.qWait(300)
        seen = {}

        def mid_reload(w, it):
            w._reload_from_disk()
            seen["same_object"] = w.scene.node_items.get(it.node_id) is it
            seen["pending"] = w._reload_pending

        r = _drag_node(w, item, 60, 80, mid=mid_reload)
        assert seen.get("same_object") is True, "reload deleted the dragged item"
        assert seen.get("pending") is True, "reload was not deferred"
        _assert_drag_exact(r, "reload-mid-drag")
        # The deferred reload ran after the release.
        assert w._reload_pending is False
    finally:
        w.close()


def run():
    test_drag_with_inspector_hidden_and_fit_on_is_exact()
    test_window_resize_mid_drag_does_not_jump()
    test_drag_pause_then_watcher_check_does_not_jump()
    test_mindmap_pause_then_watcher_check_does_not_jump()
    test_no_spurious_reload_after_drag_commit()
    test_refresh_mid_drag_is_deferred()
    test_reload_mid_drag_is_deferred()
    print("Drag-jump tests PASSED (no jump on Inspector-open, window "
          "resize, watcher tick, refresh or reload mid-drag; deferred "
          "refit/reload still run after release)")


if __name__ == "__main__":
    run()
