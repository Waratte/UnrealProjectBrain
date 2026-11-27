"""Free 2D node dragging tests: a node dragged with the mouse must
follow the cursor in BOTH x and y, in Mind Map and Node Graph alike,
and its position must survive refresh, resize, collapse/expand and a
project reload. Only an explicit Auto Layout puts it back on the tree.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_free_drag.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_free_drag.py

Root cause this guards: GraphScene.refresh() in Mind Map mode used to
recompute the XMind tree layout and overwrite every node's x/y on
every refresh, so any drag was silently snapped back. Nodes now carry
a persistent pos_manual flag (see models.Node / db._migrate_pos_manual):
a drag sets it, the tree layout only positions non-manual nodes, and
Auto Layout is the one action that clears it.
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

from unreal_project_brain.db import ProjectDB
from unreal_project_brain.gui import MainWindow

WAIT_MS = 450  # resize debounce (150 ms) + layout time


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _window():
    _app()
    tmp = tempfile.mkdtemp()
    path = str(Path(tmp) / "free_drag.db")
    w = MainWindow(path)
    w.show()
    QTest.qWait(WAIT_MS)
    return w, path


def _drag_node(w, item, dx, dy):
    """Simulate a real mouse drag of a node item by (dx, dy) view pixels."""
    view = w.view
    start = view.mapFromScene(item.scenePos() + QPointF(110, 44))  # card centre
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    for i in range(1, 11):
        QTest.mouseMove(view.viewport(),
                        start + QPoint((dx * i) // 10, (dy * i) // 10))
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                       start + QPoint(dx, dy))
    QTest.qWait(300)  # let the 200 ms move-commit timer fire
    w.scene.commit_pending_moves()
    QTest.qWait(100)


def _item(w, name):
    return w.scene.node_items[w.db.get_node_by_name(name).id]


# -- graph mode ---------------------------------------------------------------

def test_graph_drag_moves_both_axes():
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        x0, y0 = item.scenePos().x(), item.scenePos().y()
        _drag_node(w, item, 60, 80)
        x1, y1 = item.scenePos().x(), item.scenePos().y()
        assert x1 - x0 > 20, (x0, x1)
        assert y1 - y0 > 20, (y0, y1)
    finally:
        w.close()


def test_graph_drag_moves_up_and_left_too():
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        x0, y0 = item.scenePos().x(), item.scenePos().y()
        _drag_node(w, item, -50, -60)
        assert item.scenePos().x() < x0 - 20
        assert item.scenePos().y() < y0 - 20
    finally:
        w.close()


def test_dragged_edge_stays_connected():
    w, _path = _window()
    try:
        # MainMenu -Owns-> BP_MainMenuGameMode, so the edge has a live
        # endpoint on the dragged node.
        game = w.db.get_node_by_name("MyGame")
        target = w.db.get_node_by_name("BP_MainMenuGameMode")
        from unreal_project_brain.models import Edge
        w.db.add_edge(Edge(from_id=game.id, to_id=target.id, relation="Owns"))
        w.refresh_all()
        item = w.scene.node_items[target.id]
        edge = next(e for e in w.scene.edge_items if e.to_item is item)
        _drag_node(w, item, 60, 80)
        # The curve's end must sit on the moved node's left edge midpoint.
        path = edge.path()
        end = path.elementAt(path.elementCount() - 1)
        expect_x, expect_y = item.scenePos().x(), item.scenePos().y() + 44
        assert abs(end.x - expect_x) < 2, (end.x, expect_x)
        assert abs(end.y - expect_y) < 2, (end.y, expect_y)
    finally:
        w.close()


def test_graph_drag_survives_refresh_and_resize():
    w, _path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        _drag_node(w, item, 60, 80)
        x1, y1 = item.scenePos().x(), item.scenePos().y()
        w.scene.refresh()
        QTest.qWait(200)
        item = _item(w, "BP_MainMenuGameMode")
        assert abs(item.scenePos().x() - x1) < 1
        assert abs(item.scenePos().y() - y1) < 1
        w.resize(900, 650)
        QTest.qWait(WAIT_MS)
        item = _item(w, "BP_MainMenuGameMode")
        assert abs(item.scenePos().x() - x1) < 1
        assert abs(item.scenePos().y() - y1) < 1
    finally:
        w.close()


def test_drag_persists_across_reload():
    w, path = _window()
    try:
        item = _item(w, "BP_MainMenuGameMode")
        _drag_node(w, item, 60, 80)
        x1, y1 = item.scenePos().x(), item.scenePos().y()
        node = w.db.get_node(item.node_id)
        assert node.pos_manual is True
        # A fresh connection on the same file = reopening the project.
        db2 = ProjectDB(path)
        try:
            again = db2.get_node(item.node_id)
            assert again.pos_manual is True
            assert abs(again.x - x1) < 1 and abs(again.y - y1) < 1
        finally:
            db2.close()
        # And a full GUI reload from disk keeps it too.
        w._reload_from_disk()
        item = _item(w, "BP_MainMenuGameMode")
        assert abs(item.scenePos().x() - x1) < 1
        assert abs(item.scenePos().y() - y1) < 1
    finally:
        w.close()


# -- mind map mode (the mode that used to snap back) --------------------------

def test_mindmap_drag_moves_both_axes_and_sticks():
    w, _path = _window()
    try:
        w.set_view("mindmap")
        QTest.qWait(300)
        item = _item(w, "BP_MainMenuGameMode")
        x0, y0 = item.scenePos().x(), item.scenePos().y()
        _drag_node(w, item, 50, 70)
        x1, y1 = item.scenePos().x(), item.scenePos().y()
        assert x1 - x0 > 20 and y1 - y0 > 20, ((x0, y0), (x1, y1))
        assert w.db.get_node(item.node_id).pos_manual is True
        # Plain refresh must NOT snap it back to the tree position.
        w.scene.refresh()
        QTest.qWait(200)
        item = _item(w, "BP_MainMenuGameMode")
        assert abs(item.scenePos().x() - x1) < 1
        assert abs(item.scenePos().y() - y1) < 1
        assert (x1, y1) != (x0, y0)
    finally:
        w.close()


def test_mindmap_drag_survives_collapse_expand():
    w, _path = _window()
    try:
        w.set_view("mindmap")
        QTest.qWait(300)
        # Give the dragged node a branch to collapse: MyGame owns MainMenu.
        game = w.db.get_node_by_name("MyGame")
        main_menu = w.db.get_node_by_name("MainMenu")
        from unreal_project_brain.models import Edge
        w.db.add_edge(Edge(from_id=game.id, to_id=main_menu.id, relation="Owns"))
        w.refresh_all()
        QTest.qWait(200)
        item = _item(w, "MainMenu")
        _drag_node(w, item, 40, 60)
        x1, y1 = item.scenePos().x(), item.scenePos().y()
        w.scene.collapse_all()
        QTest.qWait(200)
        w.scene.expand_all()
        QTest.qWait(200)
        item = _item(w, "MainMenu")
        assert abs(item.scenePos().x() - x1) < 1
        assert abs(item.scenePos().y() - y1) < 1
    finally:
        w.close()


def test_auto_layout_resets_manual_positions():
    w, _path = _window()
    try:
        w.set_view("mindmap")
        QTest.qWait(300)
        item = _item(w, "BP_MainMenuGameMode")
        x0, y0 = item.scenePos().x(), item.scenePos().y()
        _drag_node(w, item, 50, 70)
        assert w.db.get_node(item.node_id).pos_manual is True
        w._auto_layout()
        QTest.qWait(200)
        item = _item(w, "BP_MainMenuGameMode")
        assert abs(item.scenePos().x() - x0) < 1
        assert abs(item.scenePos().y() - y0) < 1
        assert w.db.get_node(item.node_id).pos_manual is False
    finally:
        w.close()


def test_undragged_nodes_still_use_tree_layout():
    w, _path = _window()
    try:
        w.set_view("mindmap")
        QTest.qWait(300)
        # Drag one node away, leave the rest alone: a plain refresh
        # must keep the dragged node put AND keep the others on the tree.
        item = _item(w, "BP_MainMenuGameMode")
        _drag_node(w, item, 50, 70)
        tree_pos = {n.id: (x, y) for n, x, y
                    in w.scene.layout_tree(w.db.list_nodes())}
        w.scene.refresh()
        QTest.qWait(200)
        for name in ("MyGame", "MainMenu", "WBP_MainMenu"):
            node = w.db.get_node_by_name(name)
            it = w.scene.node_items[node.id]
            tx, ty = tree_pos[node.id]
            assert abs(it.scenePos().x() - tx) < 1, name
            assert abs(it.scenePos().y() - ty) < 1, name
    finally:
        w.close()


def test_old_db_without_pos_manual_migrates():
    """A DB file created before the flag existed opens fine and its
    nodes fall back to the tree layout (pos_manual False)."""
    import sqlite3
    tmp = tempfile.mkdtemp()
    path = str(Path(tmp) / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');"
        "CREATE TABLE nodes (id TEXT PRIMARY KEY, name TEXT NOT NULL,"
        " type TEXT NOT NULL DEFAULT 'System', path TEXT NOT NULL DEFAULT '',"
        " status TEXT NOT NULL DEFAULT 'Idea', tags TEXT NOT NULL DEFAULT '',"
        " notes TEXT NOT NULL DEFAULT '', purpose TEXT NOT NULL DEFAULT '',"
        " extra TEXT NOT NULL DEFAULT '{}', x REAL NOT NULL DEFAULT 0,"
        " y REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT '');"
        "CREATE TABLE edges (id TEXT PRIMARY KEY, from_id TEXT NOT NULL,"
        " to_id TEXT NOT NULL, relation TEXT NOT NULL DEFAULT 'Uses');"
        "CREATE TABLE snapshots (id TEXT PRIMARY KEY, name TEXT NOT NULL,"
        " created_at TEXT NOT NULL, data TEXT NOT NULL);")
    conn.execute("INSERT INTO nodes(id,name,type,path,status,x,y) VALUES"
                 "('g1','MyGame','Game','', 'Idea', 0, 0)")
    conn.commit()
    conn.close()
    db = ProjectDB(path)
    try:
        node = db.get_node("g1")
        assert node.pos_manual is False
        node.x, node.y = 111.0, 222.0
        node.pos_manual = True
        db.update_node(node)
        assert db.get_node("g1").pos_manual is True
    finally:
        db.close()


def run():
    test_graph_drag_moves_both_axes()
    test_graph_drag_moves_up_and_left_too()
    test_dragged_edge_stays_connected()
    test_graph_drag_survives_refresh_and_resize()
    test_drag_persists_across_reload()
    test_mindmap_drag_moves_both_axes_and_sticks()
    test_mindmap_drag_survives_collapse_expand()
    test_auto_layout_resets_manual_positions()
    test_undragged_nodes_still_use_tree_layout()
    test_old_db_without_pos_manual_migrates()
    print("Free-drag tests PASSED (2D drag in both views, edges stay "
          "connected, positions survive refresh/resize/reload, "
          "Auto Layout resets, old DBs migrate)")


if __name__ == "__main__":
    run()
