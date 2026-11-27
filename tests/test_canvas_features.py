"""Tests for drag-to-connect and the minimap (offscreen, needs PySide6).

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python tests/test_canvas_features.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF
from PySide6.QtWidgets import QApplication

from unreal_project_brain.canvas import NodeItem, PortItem
from unreal_project_brain.gui import MainWindow
from unreal_project_brain.minimap import MinimapWidget
from unreal_project_brain.models import Node


def run():
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "canvas.db")
    app = QApplication(sys.argv)
    w = MainWindow(db_path)
    w.show()
    scene = w.scene

    # 1. Every node item has a visible port on its right edge.
    assert len(scene.node_items) == 4, scene.node_items
    for nid, item in scene.node_items.items():
        assert isinstance(item, NodeItem), nid
        assert isinstance(item.port, PortItem), nid
        assert item.port.node_id == nid
        port_pos = item.port_scene_pos()
        assert abs(port_pos.x() - (item.scenePos().x() + 220)) < 1, port_pos
        assert abs(port_pos.y() - (item.scenePos().y() + 44)) < 1, port_pos
    print("drag-connect: every node has a port at its right edge (x+220, y+44)")

    # 2. drag_connect() logic: creates a real edge row in the DB and redraws it.
    a = w.db.add_node(Node(name="NodeA", type="System", path="Content/Blueprints/System/NodeA",
                           status="Idea", x=0.0, y=300.0))
    b = w.db.add_node(Node(name="NodeB", type="System", path="Content/Blueprints/System/NodeB",
                           status="Idea", x=400.0, y=300.0))
    scene.refresh()
    before = len(w.db.list_edges())
    edge = scene.drag_connect(a.id, b.id)
    assert edge is not None and edge.from_id == a.id and edge.to_id == b.id
    assert edge.relation == "Uses", edge
    assert len(w.db.list_edges()) == before + 1
    assert len(scene.edge_items) == before + 1, "edge was not redrawn on the canvas"
    print(f"drag-connect: drag_connect(NodeA -> NodeB) created edge {edge.id}, edges {before} -> {before + 1}")

    # 3. Re-dragging the same pair does not duplicate the edge; self-drag is rejected.
    again = scene.drag_connect(a.id, b.id)
    assert again is not None
    assert len(w.db.list_edges()) == before + 1, "duplicate edge created"
    assert scene.drag_connect(a.id, a.id) is None
    assert scene.drag_connect(a.id, "missing-node") is None
    print("drag-connect: duplicate drag returns existing edge, self/missing drag rejected")

    # 4. Full drag sequence via start/update/finish (the mouse-handler path).
    c = w.db.add_node(Node(name="NodeC", type="System", path="Content/Blueprints/System/NodeC",
                           status="Idea", x=0.0, y=500.0))
    d = w.db.add_node(Node(name="NodeD", type="System", path="Content/Blueprints/System/NodeD",
                           status="Idea", x=400.0, y=500.0))
    scene.refresh()
    src_item = scene.node_items[c.id]
    dst_item = scene.node_items[d.id]
    assert scene.start_drag_connect(c.id, src_item.port_scene_pos()) is True
    assert scene.drag_connect_from == c.id
    assert scene._drag_temp_line is not None
    scene.update_drag_connect(QPointF(200, 537))
    assert scene._drag_temp_line is not None
    edge2 = scene.finish_drag_connect(dst_item.scenePos() + QPointF(110, 44))
    assert edge2 is not None and edge2.from_id == c.id and edge2.to_id == d.id
    assert scene.drag_connect_from is None and scene._drag_temp_line is None
    assert any(e.from_id == c.id and e.to_id == d.id for e in w.db.list_edges())
    print("drag-connect: start -> update (temp line follows) -> finish on target creates DB edge")

    # 5. Dropping on empty space cancels without creating an edge.
    # Note: finish_drag_connect() refreshes the scene, deleting old NodeItems,
    # so re-fetch the item here instead of reusing the deleted one.
    before = len(w.db.list_edges())
    src_item = scene.node_items[c.id]
    scene.start_drag_connect(c.id, src_item.port_scene_pos())
    result = scene.finish_drag_connect(QPointF(-900, -700))  # empty canvas area
    assert result is None
    assert len(w.db.list_edges()) == before
    print("drag-connect: drop on empty space cancels, no edge created")

    # 6. Minimap exists, is visible in graph view, paints, and maps clicks to scene coords.
    assert isinstance(w.minimap, MinimapWidget)
    assert w.minimap.width() == 200 and w.minimap.height() == 140
    assert not w.minimap.isHidden(), "minimap should be visible in graph view"
    bounds = w.minimap._bounds()
    assert bounds.width() > 0 and bounds.height() > 0, bounds
    scale, ox, oy, _b = w.minimap._transform()
    assert scale > 0
    centre = w.minimap.scene_pos_for_point(QPoint(100, 70))
    assert bounds.contains(centre), (centre, bounds)
    pix = w.minimap.grab()
    assert not pix.isNull() and pix.width() == 200
    w.minimap.update()
    print(f"minimap: 200x140, bounds={bounds.width():.0f}x{bounds.height():.0f}, "
          f"centre maps to scene ({centre.x():.0f}, {centre.y():.0f}), grab OK")

    # 7. Minimap click centres the main view (no crash offscreen).
    # Zoom in first: when the whole graph already fits the viewport
    # there is nothing to pan to, so centreOn legitimately does nothing.
    w._zoom(1.5)
    app.processEvents()
    before_centre = w.view.mapToScene(w.view.viewport().rect().center())
    w.minimap._centre_on_point(QPoint(10, 10))
    after_centre = w.view.mapToScene(w.view.viewport().rect().center())
    assert (before_centre.x(), before_centre.y()) != (after_centre.x(), after_centre.y())
    print("minimap: click-to-centre moves the main view")

    # 8. Minimap hides on Board view and returns on graph view.
    w.set_view("board")
    assert w.minimap.isHidden()
    w.set_view("graph")
    assert not w.minimap.isHidden()
    print("minimap: hidden on Board, visible again on Node Graph")

    print("\nALL CANVAS FEATURE TESTS PASSED")


if __name__ == "__main__":
    run()
