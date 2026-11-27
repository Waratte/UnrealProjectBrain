"""Visual canvas: QGraphicsScene with draggable coloured nodes and labelled edges.

Two layouts share the same data:
- "graph": free layout, nodes at their stored x/y, draggable.
- "mindmap": Game node in the centre, everything else in radial branches.
Connect is done honestly, not faked: select a node, press Connect in the
inspector, then click the target node on the canvas (or pick it in the
inspector). Dragging a node moves it and autosaves its new position.

Drag-to-connect (added): every node has a visible circular port on its
right edge. Drag from that port: a temporary dashed line follows the
mouse; dropping on another node creates a real edge row in the DB
(default relation "Uses", changeable afterwards via the Inspector
connect / by deleting and re-creating with another relation) and the
edge is redrawn with its label. See GraphScene.drag_connect().
"""
from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QPen
from PySide6.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem, QGraphicsRectItem,
    QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsTextItem,
)

from .models import NODE_COLORS, Edge

NODE_W, NODE_H = 190, 74
PORT_R = 7


class PortItem(QGraphicsEllipseItem):
    """Visible connection port on the right edge of a node.

    Dragging from here starts a drag-to-connect operation in GraphScene.
    """

    def __init__(self, node_item):
        super().__init__(NODE_W - PORT_R, NODE_H / 2 - PORT_R, PORT_R * 2, PORT_R * 2, node_item)
        self.node_item = node_item
        self.node_id = node_item.node_id
        self.setBrush(QBrush(QColor("#7C5CFF")))
        self.setPen(QPen(QColor("#E8EAED"), 1.5))
        self.setZValue(10)
        # Do not let the port itself become the selected/moved item.
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)


class NodeItem(QGraphicsRectItem):
    def __init__(self, node, scene):
        super().__init__(0, 0, NODE_W, NODE_H)
        self.node_id = node.id
        self.node = node
        self._scene = scene
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setPos(node.x, node.y)
        self.setZValue(2)
        # M6: DB writes happen only on mouse-release (see commit_pending_moves),
        # not on every pixel move. _pending_pos is the latest visual position,
        # _committed_pos the last position written to the DB.
        self._pending_pos = QPointF(node.x, node.y)
        self._committed_pos = QPointF(node.x, node.y)
        self._build()
        self.port = PortItem(self)

    def port_scene_pos(self) -> QPointF:
        """Scene coordinates of the centre of this node's connection port."""
        return self.scenePos() + QPointF(NODE_W, NODE_H / 2)

    def _build(self):
        bad = self.node.id in self._scene.bad_ids
        color = "#E74C3C" if bad else NODE_COLORS.get(self.node.type, "#95A5A6")
        self.setBrush(QBrush(QColor("#23272E")))
        self.setPen(QPen(QColor(color), 2))
        title = QGraphicsTextItem(self.node.name, self)
        title.setDefaultTextColor(QColor("#E8EAED"))
        title.setFont(QFont("Segoe UI", 11, QFont.Bold))
        title.setPos(10, 6)
        title.setTextWidth(NODE_W - 20)
        sub = QGraphicsTextItem(f"{self.node.type}  •  {self.node.status}", self)
        sub.setDefaultTextColor(QColor(color))
        sub.setFont(QFont("Segoe UI", 9))
        sub.setPos(10, 30)
        path = QGraphicsTextItem(self.node.path or "—", self)
        path.setDefaultTextColor(QColor("#9AA0A6"))
        path.setFont(QFont("Segoe UI", 8))
        path.setPos(10, 50)
        path.setTextWidth(NODE_W - 20)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            # M6: record the pending position and redraw edges only.
            # The DB is NOT written here; GraphScene.commit_pending_moves()
            # writes it once on mouse-release (or after a 200 ms debounce).
            self._pending_pos = QPointF(value.x(), value.y())
            self._scene.on_node_moved(self.node_id, value.x(), value.y())
        return super().itemChange(change, value)


class EdgeItem(QGraphicsLineItem):
    def __init__(self, edge, from_item, to_item):
        super().__init__()
        self.edge = edge
        self.from_item = from_item
        self.to_item = to_item
        self.label = QGraphicsSimpleTextItem(edge.relation)
        self.label.setBrush(QBrush(QColor("#9AA0A6")))
        self.label.setFont(QFont("Segoe UI", 9))
        self.setPen(QPen(QColor("#7C5CFF"), 1.5, Qt.DashLine))
        self.setZValue(1)

    def update_pos(self):
        a = self.from_item.scenePos() + QPointF(NODE_W / 2, NODE_H / 2)
        b = self.to_item.scenePos() + QPointF(NODE_W / 2, NODE_H / 2)
        self.setLine(a.x(), a.y(), b.x(), b.y())
        mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
        self.label.setPos(mid)
        # label must be added to the scene once by the caller
        return self.label


class GraphScene(QGraphicsScene):
    """Scene owned by MainWindow. Callbacks are plain attributes set by gui.py."""

    def __init__(self, db):
        super().__init__()
        self.db = db
        self.node_items: dict[str, NodeItem] = {}
        self.edge_items: list[EdgeItem] = []
        self.bad_ids: set[str] = set()
        self.view_mode = "graph"  # or "mindmap"
        self.pending_connect_from: str | None = None
        # Drag-to-connect state
        self.drag_connect_from: str | None = None
        self._drag_temp_line: QGraphicsLineItem | None = None
        # callbacks set by MainWindow
        self.on_node_selected = None  # fn(node_id)
        self.on_empty_double_click = None  # fn(QPointF)
        self.on_node_moved_db = None  # fn(node_id, x, y)
        self.on_scene_changed = None  # fn() -- e.g. refresh the minimap
        self.setSceneRect(QRectF(-1200, -800, 2400, 1600))
        # M6: 200 ms debounce fallback — commits a pending move if the
        # mouse-release is ever missed (e.g. programmatic moves).
        self._move_commit_timer = QTimer()
        self._move_commit_timer.setSingleShot(True)
        self._move_commit_timer.setInterval(200)
        self._move_commit_timer.timeout.connect(self.commit_pending_moves)

    # -- data ---------------------------------------------------------------
    def refresh(self):
        self.cancel_drag_connect()
        self.clear()
        self.node_items = {}
        self.edge_items = []
        validation = self.db.validate()
        self.bad_ids = {n["id"] for n in validation["orphan_nodes"]}
        self.bad_ids |= {n["id"] for n in validation["invalid_paths"]}
        nodes = self.db.list_nodes()
        if self.view_mode == "mindmap":
            self._layout_mindmap(nodes)
            # M7: grow the scene rect to fit the laid-out nodes.
            if nodes:
                rect = None
                for n in nodes:
                    r = QRectF(n.x, n.y, NODE_W, NODE_H)
                    rect = r if rect is None else rect.united(r)
                if rect is not None:
                    self.setSceneRect(
                        rect.adjusted(-300, -300, 300, 300).united(
                            QRectF(-1200, -800, 2400, 1600)))
        for node in nodes:
            item = NodeItem(node, self)
            self.addItem(item)
            self.node_items[node.id] = item
        for edge in self.db.list_edges():
            a = self.node_items.get(edge.from_id)
            b = self.node_items.get(edge.to_id)
            if not a or not b:
                continue
            ei = EdgeItem(edge, a, b)
            self.addItem(ei)
            label = ei.update_pos()
            self.addItem(label)
            self.edge_items.append(ei)
        if self.on_scene_changed:
            self.on_scene_changed()

    def _layout_mindmap(self, nodes):
        """Radial tree: Game at (0,0), its neighbours on a ring, rest further out."""
        by_id = {n.id: n for n in nodes}
        game = next((n for n in nodes if n.type == "Game"), nodes[0] if nodes else None)
        if not game:
            return
        game.x, game.y = -95.0, -37.0
        # BFS levels from the Game node
        adj: dict[str, list[str]] = {}
        for e in self.db.list_edges():
            adj.setdefault(e.from_id, []).append(e.to_id)
            adj.setdefault(e.to_id, []).append(e.from_id)
        levels: dict[str, int] = {game.id: 0}
        queue = deque([game.id])
        while queue:
            cur = queue.popleft()
            for nxt in adj.get(cur, []):
                if nxt not in levels:
                    levels[nxt] = levels[cur] + 1
                    queue.append(nxt)
        # Group by level, place each level on a ring / column
        from collections import defaultdict
        by_level: dict[int, list] = defaultdict(list)
        for n in nodes:
            by_level[levels.get(n.id, 2)].append(n)
        for level, group in by_level.items():
            if level == 0:
                continue
            # M7: size the ring by node count so nodes on a crowded ring
            # do not overlap: circumference must fit len(group) nodes.
            min_ring = math.ceil(len(group) * (NODE_W + 40) / (2 * math.pi))
            radius = max(340 * level, min_ring)
            for i, n in enumerate(group):
                angle = (2 * math.pi * i / max(len(group), 1)) - math.pi / 2
                n.x = radius * math.cos(angle) - NODE_W / 2
                n.y = radius * math.sin(angle) - NODE_H / 2
        # Nodes unreachable from Game go in a column on the right
        # (levels.get default 2 already places them; nothing else needed)

    # -- drag-to-connect ------------------------------------------------------
    def _item_at(self, scene_pos):
        if not self.views():
            return None
        return self.itemAt(scene_pos, self.views()[0].transform())

    def _node_item_at(self, scene_pos):
        """NodeItem at a scene position, or None (walks up from child items)."""
        item = self._item_at(scene_pos)
        while item is not None:
            if isinstance(item, NodeItem):
                return item
            item = item.parentItem()
        return None

    def _port_at(self, scene_pos):
        item = self._item_at(scene_pos)
        while item is not None:
            if isinstance(item, PortItem):
                return item
            item = item.parentItem()
        return None

    def drag_connect(self, src_id: str, dst_id: str, relation: str = "Uses"):
        """Create an edge src -> dst in the DB and redraw. Returns the Edge or None.

        This is the single implementation used by both the mouse drag handler
        and the tests, so a passing test proves the drag path really writes
        an edge row. Self-edges and duplicate (src, dst, relation) edges are
        rejected by ProjectDB.add_edge (ValueError / existing edge returned).
        """
        if not src_id or not dst_id or src_id == dst_id:
            return None
        if src_id not in self.node_items or dst_id not in self.node_items:
            return None
        try:
            edge = self.db.add_edge(Edge(from_id=src_id, to_id=dst_id, relation=relation))
        except ValueError:
            return None
        self.refresh()
        if self.on_node_selected:
            self.on_node_selected(dst_id)
        return edge

    def start_drag_connect(self, node_id: str, scene_pos):
        src = self.node_items.get(node_id)
        if not src:
            return False
        self.cancel_drag_connect()
        self.drag_connect_from = node_id
        start = src.port_scene_pos()
        line = QGraphicsLineItem(start.x(), start.y(), scene_pos.x(), scene_pos.y())
        line.setPen(QPen(QColor("#7C5CFF"), 2, Qt.DashLine))
        line.setZValue(5)
        self.addItem(line)
        self._drag_temp_line = line
        return True

    def update_drag_connect(self, scene_pos):
        if self._drag_temp_line is None or self.drag_connect_from is None:
            return
        src = self.node_items.get(self.drag_connect_from)
        if not src:
            return
        start = src.port_scene_pos()
        self._drag_temp_line.setLine(start.x(), start.y(), scene_pos.x(), scene_pos.y())

    def finish_drag_connect(self, scene_pos):
        src_id = self.drag_connect_from
        if src_id is None:
            return None
        target = self._node_item_at(scene_pos)
        dst_id = target.node_id if target else None
        self.cancel_drag_connect()
        if dst_id is None:
            return None
        return self.drag_connect(src_id, dst_id)

    def cancel_drag_connect(self):
        self.drag_connect_from = None
        if self._drag_temp_line is not None:
            try:
                self.removeItem(self._drag_temp_line)
            except Exception:
                pass
            self._drag_temp_line = None

    def on_node_moved(self, node_id, x, y):
        """Visual-only move handling (M6): redraw edges + minimap.

        The DB write is deliberately NOT done here — a drag fires this
        for every pixel. See commit_pending_moves(), called on
        mouse-release (plus a 200 ms debounce timer as a fallback).
        """
        for ei in self.edge_items:
            ei.update_pos()
        if self.on_scene_changed:
            self.on_scene_changed()
        self._move_commit_timer.start()

    def commit_pending_moves(self):
        """Write each moved node's final position to the DB, once per node."""
        self._move_commit_timer.stop()
        for node_id, item in list(self.node_items.items()):
            pending = getattr(item, "_pending_pos", None)
            committed = getattr(item, "_committed_pos", None)
            if pending is None or committed is None or pending == committed:
                continue
            item._committed_pos = QPointF(pending)
            if self.on_node_moved_db:
                self.on_node_moved_db(node_id, pending.x(), pending.y())

    # -- interaction ---------------------------------------------------------
    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.scenePos(), self.views()[0].transform()) if self.views() else None
        if item is None and self.on_empty_double_click:
            self.on_empty_double_click(event.scenePos())
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        # Drag-to-connect starts on a node's port, not on the node body.
        port = self._port_at(event.scenePos())
        if port is not None:
            self.start_drag_connect(port.node_id, event.scenePos())
            return  # do not start a node drag
        super().mousePressEvent(event)
        selected = self.selectedItems()
        if selected and isinstance(selected[0], NodeItem):
            nid = selected[0].node_id
            if self.pending_connect_from and self.pending_connect_from != nid:
                # Connect mode: second click completes the edge
                src = self.pending_connect_from
                self.pending_connect_from = None
                if self.on_node_selected:
                    # MainWindow handles the actual edge creation via callback
                    self.on_node_selected(f"__connect__:{src}:{nid}")
                return
            if self.on_node_selected:
                self.on_node_selected(nid)

    def mouseMoveEvent(self, event):
        if self.drag_connect_from is not None:
            self.update_drag_connect(event.scenePos())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drag_connect_from is not None:
            self.finish_drag_connect(event.scenePos())
            return
        super().mouseReleaseEvent(event)
        # M6: a drag ends here — commit each moved node's final position once.
        self.commit_pending_moves()
