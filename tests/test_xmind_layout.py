"""XMind-style layout + UI/UX regression tests (offscreen, needs PySide6).

Guards the exact bugs from the user's screenshot (2026-11-27):
- nodes rendered as tiny empty rectangles far right (fit to the fixed
  2400x1600 scene rect -> scale 0.26; node labels garbage-collected
  because they were bare locals in NodeItem._build)
- left dock ~530 px wide (a third of the window)
- MainMenu cut off in the folder tree
- long straight diagonal edges, huge empty canvas

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python tests/test_xmind_layout.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtWidgets import QApplication, QGraphicsPathItem, QGraphicsSimpleTextItem

from unreal_project_brain.canvas import NODE_H, NODE_W
from unreal_project_brain.gui import MainWindow
from unreal_project_brain.models import Edge, Node
from unreal_project_brain.theme import apply_theme


def _rects_overlap(a: QRectF, b: QRectF, tol: float = 4.0) -> bool:
    inter = a.intersected(b)
    return inter.width() > tol and inter.height() > tol


def run():
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "xmind.db")
    app = QApplication(sys.argv)
    apply_theme(app)
    w = MainWindow(db_path)
    w.resize(1600, 1000)
    w.show()
    app.processEvents()
    w._fit_view()  # refit after the resize, as a user would (Fit button)
    app.processEvents()

    # 1. Labels exist and are readable: every node card keeps its text
    #    items alive (the GC bug made them empty rectangles).
    for nid, item in w.scene.node_items.items():
        texts = [c.text() for c in item.childItems()
                 if isinstance(c, QGraphicsSimpleTextItem)]
        # Title may be elided for long names, so check the visible prefix.
        assert any(t.startswith(item.node.name[:12]) for t in texts), (item.node.name, texts)
        assert any(item.node.type in t for t in texts), texts
    print("labels: every node card keeps its title + type/status text alive")

    # 2. Fit is to the content, not the old fixed scene rect: nodes must
    #    render at a readable size on a 1600x1000 window. The scene rect
    #    is content + viewport-sized pan margins (GraphScene._pan_margins:
    #    ~1 viewport on each side, so middle-drag/Space+drag can pan in
    #    both axes at any zoom), so it IS larger than the content — but
    #    it must stay derived from the content, never a huge fixed
    #    canvas like the old 2400x1600. The fit scale and node width
    #    above are the real guards for the tiny-nodes bug.
    scale = w.view.transform().m11()
    assert scale >= 0.7, f"fit scale too small: {scale}"
    assert NODE_W * scale >= 140, f"node on-screen width {NODE_W * scale:.0f}px"
    sr = w.scene.sceneRect()
    cr = w.scene.content_rect()
    vp = w.view.viewport().size()
    assert sr.contains(cr), f"scene rect {sr} does not contain content {cr}"
    assert sr.width() < cr.width() + 2 * vp.width() / scale + 100, \
        f"scene rect too wide: {sr}"
    assert sr.height() < cr.height() + 2 * vp.height() / scale + 100, \
        f"scene rect too tall: {sr}"
    print(f"fit: scale={scale:.2f}, node on-screen width={NODE_W * scale:.0f}px, "
          f"scene rect {sr.width():.0f}x{sr.height():.0f}")

    # 3. Left dock is narrow; the folder tree is not cut off by it.
    docks = {d.windowTitle(): d.width() for d in w.findChildren(type(w.inspector_dock))}
    assert docks.get("Project", 9999) <= 360, docks
    assert docks.get("Inspector", 9999) <= 380, docks
    print(f"docks: {docks}")

    # 4. Mind Map (XMind logic chart): no overlaps, Game centred,
    #    branches on BOTH sides, curved edges with labels.
    # The seed has only one level-1 branch (MainMenu), so add a second
    # one first — a single-branch tree legitimately sits on one side.
    game = w.db.get_node_by_name("MyGame")
    second = w.db.add_node(Node(name="FirstLevel", type="Map",
                                path="Content/Maps/FirstLevel", status="Idea",
                                x=0.0, y=0.0))
    w.db.add_edge(Edge(from_id=game.id, to_id=second.id, relation="Owns"))
    w.set_view("mindmap")
    app.processEvents()
    rects = {}
    for nid, item in w.scene.node_items.items():
        r = QRectF(item.scenePos().x(), item.scenePos().y(), NODE_W, NODE_H)
        rects[nid] = r
    ids = list(rects)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            assert not _rects_overlap(rects[ids[i]], rects[ids[j]]), \
                f"mindmap nodes overlap: {ids[i]} vs {ids[j]}"
    game = w.db.get_node_by_name("MyGame")
    gx = rects[game.id].x()
    sides = [1 if rects[nid].x() > gx else -1 for nid in rects if nid != game.id]
    assert 1 in sides and -1 in sides, f"branches only on one side: {sides}"
    assert abs(rects[game.id].center().x()) < 400, "Game node not near centre"
    assert all(isinstance(e, QGraphicsPathItem) for e in w.scene.edge_items), \
        "edges must be curved paths, not straight lines"
    assert all(e.label.text() for e in w.scene.edge_items), "edge labels missing"
    print(f"mindmap: {len(rects)} nodes, no overlaps, branches on both sides, "
          f"{len(w.scene.edge_items)} curved labelled edges")

    # 5. Collapse: double-click path hides a branch's descendants.
    main = w.db.get_node_by_name("MainMenu")
    assert w.scene.toggle_collapse(main.id) is True
    w.scene.refresh()
    assert "WBP_MainMenu" not in [it.node.name for it in w.scene.node_items.values()], \
        "collapsed branch still visible"
    assert w.scene.toggle_collapse(main.id) is False
    w.scene.refresh()
    assert "WBP_MainMenu" in [it.node.name for it in w.scene.node_items.values()]
    print("collapse: double-click hides/shows a branch's descendants")

    # 6. Graph mode de-overlaps nodes stacked at (0,0) (1-click creates).
    w.set_view("graph")
    for name in ("StackA", "StackB", "StackC"):
        w.db.add_node(Node(name=name, type="System",
                           path=f"Content/Blueprints/System/{name}",
                           status="Idea", x=0.0, y=0.0))
    w.scene.refresh()
    spots = {(round(it.scenePos().x()), round(it.scenePos().y()))
             for it in w.scene.node_items.values()}
    assert len(spots) == len(w.scene.node_items), "stacked nodes were not de-overlapped"
    print(f"graph de-overlap: {len(w.scene.node_items)} nodes on distinct spots")

    # 7. Refresh does not reset the user's zoom/pan.
    w._zoom(1.25)
    before = w.view.transform().m11()
    w.refresh_all()
    after = w.view.transform().m11()
    assert abs(before - after) < 0.01, f"refresh reset zoom {before} -> {after}"
    print(f"zoom stable across refresh: {before:.2f} -> {after:.2f}")

    # 8. Auto Layout works and the window renders (saved for eyeballing).
    w._auto_layout()
    app.processEvents()
    pix = w.grab()
    assert not pix.isNull() and pix.width() == 1600
    out = Path(tmp) / "xmind_after.png"
    pix.save(str(out))
    assert out.stat().st_size > 1000
    print(f"render: window grab saved ({out.stat().st_size} bytes)")

    print("\nALL XMIND LAYOUT TESTS PASSED")


if __name__ == "__main__":
    run()
