"""Visual canvas: QGraphicsScene with draggable coloured nodes and
curved, labelled branches — XMind-style.

What XMind does, and what this canvas now does:
- One central topic (the Game node) with main branches radiating
  left and right, balanced by subtree size; every deeper level
  continues on its parent's side. One idea per node, one parent
  per node in the tree (extra edges are drawn as curves too).
- Branches are smooth cubic curves from one node's edge to the
  next node's edge — never straight centre-to-centre diagonals.
- Labels are always readable: every text item is kept in a Python
  reference (see NodeItem._texts), because a QGraphicsTextItem
  created as a bare local is garbage-collected by PySide and the
  node renders as an empty rectangle. That GC bug was the cause of
  the "tiny empty nodes" in the user's screenshot, together with
  _fit_view fitting the fixed 2400x1600 scene rect (scale 0.26).
- Fit is to the *content* bounding rect, capped at 100% zoom, and
  refreshes never reset the user's zoom/pan.

Two layouts share the same data:
- "mindmap": XMind logic-chart layout, computed in memory (never
  written to the DB). Double-click a branch node to collapse/expand
  its descendants; toolbar buttons collapse/expand all.
- "graph": free layout, nodes at their stored x/y, draggable.
  If stored positions are degenerate (several nodes stacked on
  exactly the same spot, e.g. all at 0,0 from 1-click creates) the
  scene de-overlaps them with the tree layout and persists it.

Connect is done honestly, not faked: drag from a node's purple
port, or select a node, press Connect in the inspector, then click
the target node. Both paths write a real edge row to the DB.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem,
    QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsSimpleTextItem, QGraphicsView,
)

from .models import NODE_COLORS, Edge, RELATION_COLORS, STATUS_COLORS
from .theme import COLORS, mix_color

NODE_W, NODE_H = 220, 88
PORT_R = 7
H_GAP = 90   # horizontal gap between tree levels
V_GAP = 30   # vertical gap between sibling nodes
COLLAPSE_R = 9


def _elide(text: str, font: QFont, width: float) -> str:
    return QFontMetricsF(font).elidedText(text, Qt.ElideRight, int(width))


class PortItem(QGraphicsEllipseItem):
    """Visible connection port on the right edge of a node.

    Dragging from here starts a drag-to-connect operation in GraphScene.
    """

    def __init__(self, node_item):
        super().__init__(NODE_W - PORT_R, NODE_H / 2 - PORT_R, PORT_R * 2, PORT_R * 2, node_item)
        self.node_item = node_item
        self.node_id = node_item.node_id
        self.setBrush(QBrush(QColor(COLORS["accent"])))
        self.setPen(QPen(QColor(COLORS["text"]), 1.5))
        self.setZValue(10)
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)


class NodeItem(QGraphicsRectItem):
    """One node card. ALL child items are kept in self._texts / named
    attributes: PySide garbage-collects a QGraphicsItem wrapper with no
    Python reference, deleting the underlying C++ item, which used to
    make every node render as an empty rectangle.

    Look (see theme.py): a rounded card in the node fill, a coloured
    header strip and border in the type colour, a status-coloured dot,
    and a soft accent glow + accent border when selected. Hovering
    lightens the fill. The card is painted by paint(), not by the
    inherited rect painter, so the corners can be rounded."""

    def __init__(self, node, scene):
        super().__init__(0, 0, NODE_W, NODE_H)
        self.node_id = node.id
        self.node = node
        self._scene = scene
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setAcceptHoverEvents(True)
        self.setPos(node.x, node.y)
        self.setZValue(2)
        self._pending_pos = QPointF(node.x, node.y)
        self._committed_pos = QPointF(node.x, node.y)
        self._hovered = False
        self._texts: list = []  # every text/shape child, kept alive
        self._build()
        self.port = PortItem(self)
        self.collapse_badge = None

    def port_scene_pos(self) -> QPointF:
        return self.scenePos() + QPointF(NODE_W, NODE_H / 2)

    def boundingRect(self) -> QRectF:
        # A few px of margin: the selected glow stroke extends past
        # the card edge and would otherwise be clipped.
        return QRectF(-6, -6, NODE_W + 12, NODE_H + 12)

    def _type_color(self) -> str:
        bad = self.node.id in self._scene.bad_ids
        return COLORS["error"] if bad else NODE_COLORS.get(self.node.type, NODE_COLORS["System"])

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(0, 0, NODE_W, NODE_H)
        path = QPainterPath()
        path.addRoundedRect(rect, 10, 10)
        selected = self.isSelected()
        if selected:
            # Soft accent glow around the card.
            glow = QColor(COLORS["accent"])
            glow.setAlpha(70)
            painter.setPen(QPen(glow, 7))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)
        # Card fill — lighter while hovered.
        fill = COLORS["node_hover"] if self._hovered else COLORS["node"]
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(fill)))
        painter.drawPath(path)
        # Coloured header strip (type colour), clipped to the rounded
        # top corners so it never pokes out of the card.
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(QRectF(0, 0, NODE_W, 7), QColor(self._type_color()))
        painter.restore()
        # Border: type colour, accent when selected.
        border = QColor(COLORS["accent"]) if selected else QColor(self._type_color())
        painter.setPen(QPen(border, 2.5 if selected else 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

    def hoverEnterEvent(self, event):
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def _build(self):
        color = self._type_color()
        # Status dot, top-right, in the status colour.
        dot = QGraphicsEllipseItem(NODE_W - 24, 13, 10, 10, self)
        dot.setBrush(QBrush(QColor(STATUS_COLORS.get(self.node.status, color))))
        dot.setPen(QPen(QColor(COLORS["node"]), 1))
        self._texts.append(dot)
        # Title — elided so long names never overflow the card.
        title_font = QFont("Segoe UI", 12, QFont.Bold)
        title = QGraphicsSimpleTextItem(_elide(self.node.name, title_font, NODE_W - 40), self)
        title.setBrush(QBrush(QColor(COLORS["text"])))
        title.setFont(title_font)
        title.setPos(10, 12)
        self._texts.append(title)
        # Type (type colour, bold) + status (status colour) on one line.
        type_font = QFont("Segoe UI", 9, QFont.Bold)
        type_item = QGraphicsSimpleTextItem(self.node.type, self)
        type_item.setBrush(QBrush(QColor(color)))
        type_item.setFont(type_font)
        type_item.setPos(10, 38)
        self._texts.append(type_item)
        type_w = QFontMetricsF(type_font).horizontalAdvance(self.node.type)
        sub_font = QFont("Segoe UI", 9)
        status_item = QGraphicsSimpleTextItem(f"•  {self.node.status}", self)
        status_item.setBrush(QBrush(QColor(STATUS_COLORS.get(self.node.status, color))))
        status_item.setFont(sub_font)
        status_item.setPos(10 + type_w + 8, 38)
        self._texts.append(status_item)
        # Path, elided.
        path_font = QFont("Segoe UI", 8)
        path = QGraphicsSimpleTextItem(
            _elide(self.node.path or "—", path_font, NODE_W - 20), self)
        path.setBrush(QBrush(QColor(COLORS["muted"])))
        path.setFont(path_font)
        path.setPos(10, 60)
        self._texts.append(path)

    def set_collapse_badge(self, collapsed: bool):
        """Small ▾ / ▸ badge, bottom-right, for branch nodes in Mind Map."""
        if self.collapse_badge is None:
            badge = QGraphicsSimpleTextItem("▸", self)
            badge.setBrush(QBrush(QColor(COLORS["text"])))
            badge.setFont(QFont("Segoe UI", 11, QFont.Bold))
            badge.setPos(NODE_W - 22, NODE_H - 24)
            badge.setZValue(11)
            self.collapse_badge = badge
            self._texts.append(badge)
        self.collapse_badge.setText("▸" if collapsed else "▾")

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._pending_pos = QPointF(value.x(), value.y())
            self._scene.on_node_moved(self.node_id, value.x(), value.y())
        if change == QGraphicsItem.ItemSelectedHasChanged:
            # The border/glow is painted by paint() — just repaint.
            self.update()
        return super().itemChange(change, value)


class EdgeItem(QGraphicsPathItem):
    """A smooth cubic branch curve, with a pill label at its midpoint.

    The curve takes the relation's colour (see RELATION_COLORS) and
    the label pill is a dark tint of the same colour, so each kind of
    connection reads at a glance instead of every edge being violet."""

    def __init__(self, edge, from_item, to_item):
        super().__init__()
        self.edge = edge
        self.from_item = from_item
        self.to_item = to_item
        self._rel_color = RELATION_COLORS.get(edge.relation, COLORS["accent"])
        self.setPen(QPen(QColor(self._rel_color), 2))
        self.setZValue(1)
        # Label + its background pill — both kept alive as attributes.
        self.label = QGraphicsSimpleTextItem(edge.relation)
        self.label.setBrush(QBrush(QColor(COLORS["text"])))
        self.label.setFont(QFont("Segoe UI", 9))
        self.label.setZValue(2)
        self.label_bg = QGraphicsRectItem()
        self.label_bg.setBrush(QBrush(QColor(mix_color(self._rel_color, COLORS["panel"], 0.28))))
        self.label_bg.setPen(QPen(QColor(self._rel_color), 1))
        self.label_bg.setZValue(1)

    def update_pos(self):
        a = self.from_item.scenePos()
        b = self.to_item.scenePos()
        # Attach to the facing edges, never the centres.
        if b.x() >= a.x():
            start = QPointF(a.x() + NODE_W, a.y() + NODE_H / 2)
            end = QPointF(b.x(), b.y() + NODE_H / 2)
        else:
            start = QPointF(a.x(), a.y() + NODE_H / 2)
            end = QPointF(b.x() + NODE_W, b.y() + NODE_H / 2)
        dx = max(40.0, abs(end.x() - start.x()) / 2)
        path = QPainterPath(start)
        path.cubicTo(QPointF(start.x() + dx, start.y()),
                     QPointF(end.x() - dx, end.y()), end)
        self.setPath(path)
        mid = QPointF((start.x() + end.x()) / 2, (start.y() + end.y()) / 2)
        br = self.label.boundingRect()
        self.label_bg.setRect(mid.x() - br.width() / 2 - 5, mid.y() - br.height() / 2 - 2,
                              br.width() + 10, br.height() + 4)
        self.label.setPos(mid.x() - br.width() / 2, mid.y() - br.height() / 2)
        return self.label, self.label_bg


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
        self.drag_connect_from: str | None = None
        self._drag_temp_line: QGraphicsLineItem | None = None
        self.collapsed: set[str] = set()
        self.children_map: dict[str, list[str]] = {}
        self._tree_root_id: str | None = None
        self.on_node_selected = None
        self.on_empty_double_click = None
        self.on_node_moved_db = None
        self.on_scene_changed = None
        # Node-drag state (see refresh() / mouseReleaseEvent): while a
        # node is being dragged, the scene items must NOT be destroyed
        # — a refresh/reload mid-drag deletes the item under the cursor
        # and the node jumps back to its last saved position.
        self._node_drag_active = False
        self._refresh_pending = False
        # Called when a node drag ends (gui.py runs anything that was
        # deferred mid-drag: pending refit / reload).
        self.on_drag_finished = None
        self.setSceneRect(QRectF(-400, -300, 800, 600))
        self._move_commit_timer = QTimer()
        self._move_commit_timer.setSingleShot(True)
        self._move_commit_timer.setInterval(200)
        self._move_commit_timer.timeout.connect(self.commit_pending_moves)

    def drawBackground(self, painter, rect):
        # Dark canvas + a subtle dot grid (Figma/Obsidian style): the
        # dots give the empty canvas texture and make panning readable
        # without adding any visual noise at fit zoom.
        super().drawBackground(painter, rect)
        painter.fillRect(rect, QColor(COLORS["canvas"]))
        step = 28.0
        x0 = math.floor(rect.left() / step) * step
        y0 = math.floor(rect.top() / step) * step
        dots = []
        x = x0
        while x <= rect.right():
            y = y0
            while y <= rect.bottom():
                dots.append(QPointF(x, y))
                y += step
            x += step
        painter.setPen(QPen(QColor(255, 255, 255, 14)))
        painter.drawPoints(dots)

    # -- content bounds ------------------------------------------------------
    def content_rect(self) -> QRectF:
        """Tight bounding rect of all node cards (what Fit should fit)."""
        rect = None
        for item in self.node_items.values():
            r = QRectF(item.scenePos().x(), item.scenePos().y(), NODE_W, NODE_H)
            rect = r if rect is None else rect.united(r)
        return rect if rect is not None else QRectF(-200, -150, 400, 300)

    def _pan_margins(self):
        """Pan margins in scene units — one viewport on each side.

        Scrollbar ranges are (scene size - viewport size), so a scene
        rect only 160/120 px larger than the content gives a ZERO
        vertical range whenever the content is shorter than the
        viewport (the seed project is wide but short) — which is why
        middle-drag and Space+drag used to pan in X only: the
        scrollbar-based pan had nowhere to go in Y. Margins of one
        viewport (in scene units, so they stay right at any zoom)
        give a non-zero range in both axes; the fixed 160/120 px stay
        as a minimum for tiny viewports. The pan is still clamped —
        the user can only ever go ~1 viewport past the content, never
        into empty void.
        """
        mx, my = 160.0, 120.0
        try:
            views = self.views()
            if views:
                view = views[0]
                vp = view.viewport().size()
                scale = view.transform().m11()
                if scale > 0 and vp.width() > 0 and vp.height() > 0:
                    mx = max(mx, vp.width() / scale)
                    my = max(my, vp.height() / scale)
        except Exception:
            pass
        return mx, my

    def _update_scene_rect(self):
        """Scene rect = content + pan margins (see _pan_margins).

        Best-effort: a failure here must never break a refresh or a
        drag, so it swallows errors and leaves the old rect in place.
        """
        try:
            mx, my = self._pan_margins()
            self.setSceneRect(self.content_rect().adjusted(-mx, -my, mx, my))
        except Exception:
            pass

    # -- tree (XMind logic chart) -------------------------------------------
    def build_tree(self, nodes):
        """BFS tree from the Game node over undirected edges.

        Returns (root_id, children, parent, orphans): each node has one
        parent, children are ordered deterministically by type then name.
        """
        by_id = {n.id: n for n in nodes}
        game = next((n for n in nodes if n.type == "Game"), nodes[0] if nodes else None)
        if not game:
            return None, {}, {}, list(nodes)
        adj: dict[str, list[str]] = defaultdict(list)
        for e in self.db.list_edges():
            if e.from_id in by_id and e.to_id in by_id:
                adj[e.from_id].append(e.to_id)
                adj[e.to_id].append(e.from_id)
        for k in adj:
            adj[k] = sorted(set(adj[k]), key=lambda nid: (by_id[nid].type, by_id[nid].name))
        children: dict[str, list[str]] = defaultdict(list)
        parent: dict[str, str] = {}
        seen = {game.id}
        queue = deque([game.id])
        while queue:
            cur = queue.popleft()
            for nxt in adj.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    parent[nxt] = cur
                    children[cur].append(nxt)
                    queue.append(nxt)
        orphans = [n for n in nodes if n.id not in seen]
        return game.id, children, parent, orphans

    def _subtree_units(self, nid, children):
        """Height of a subtree in node units (leaf = 1)."""
        kids = [c for c in children.get(nid, []) if c not in self.collapsed]
        if not kids:
            return 1
        return sum(self._subtree_units(c, children) for c in kids)

    def layout_tree(self, nodes):
        """XMind logic chart, in memory only (positions are NOT saved).

        Root centred; level-1 branches split left/right, balanced by
        subtree size (largest first, alternating sides); deeper levels
        stay on their parent's side. Siblings never overlap: a parent
        sits on the vertical midpoint of its children.
        Returns the list of (node, x, y) positions.
        """
        root_id, children, _parent, orphans = self.build_tree(nodes)
        self.children_map = {k: list(v) for k, v in children.items()}
        self._tree_root_id = root_id
        if root_id is None:
            return []
        by_id = {n.id: n for n in nodes}
        visible_children = {k: [c for c in v if c not in self.collapsed]
                            for k, v in children.items()}
        # Side for each level-1 branch: alternate right/left, largest first.
        side: dict[str, int] = {root_id: 0}
        lvl1 = sorted(visible_children.get(root_id, []),
                      key=lambda nid: -self._subtree_units(nid, visible_children))
        for i, nid in enumerate(lvl1):
            side[nid] = 1 if i % 2 == 0 else -1
        # Propagate side down the tree.
        queue = deque(lvl1)
        while queue:
            cur = queue.popleft()
            for nxt in visible_children.get(cur, []):
                side[nxt] = side[cur]
                queue.append(nxt)
        unit = NODE_H + V_GAP
        positions: dict[str, tuple[float, float]] = {}
        cursor = [0.0]  # next free leaf slot, in node units

        def place(nid, depth):
            kids = visible_children.get(nid, [])
            if not kids:
                y = cursor[0] * unit
                cursor[0] += 1
            else:
                tops = []
                for c in kids:
                    place(c, depth + 1)
                    tops.append(positions[c][1])
                y = (tops[0] + tops[-1]) / 2
            if depth == 0:
                x = -NODE_W / 2
            else:
                x = side[nid] * depth * (NODE_W + H_GAP)
                if side[nid] < 0:
                    x -= NODE_W
            positions[nid] = (x, y)

        place(root_id, 0)
        # Centre the whole tree vertically on the root.
        root_y = positions[root_id][1]
        for nid in positions:
            x, y = positions[nid]
            positions[nid] = (x, y - root_y - NODE_H / 2)
        # Orphans: a labelled row below the tree, never scattered far away.
        if orphans:
            bottom = max(y + NODE_H for _, y in positions.values())
            left = min(x for x, _ in positions.values())
            for i, n in enumerate(sorted(orphans, key=lambda n: n.name)):
                positions[n.id] = (left + i * (NODE_W + 40), bottom + 110)
        return [(by_id[nid], x, y) for nid, (x, y) in positions.items()]

    def apply_tree_layout(self, persist: bool = False, only_ids=None,
                          clear_manual: bool = True):
        """Apply the XMind tree layout; persist positions to the DB if asked
        (Auto Layout button). Returns the number of nodes laid out.

        only_ids restricts the layout to those nodes (used by the
        graph-mode de-overlap, which must not move hand-placed nodes).
        clear_manual resets the free-drag flag: Auto Layout is the one
        explicit action that takes manual positions back to the tree.
        """
        nodes = self.db.list_nodes()
        placed = self.layout_tree(nodes)
        count = 0
        for node, x, y in placed:
            if only_ids is not None and node.id not in only_ids:
                continue
            node.x, node.y = float(x), float(y)
            if clear_manual:
                node.pos_manual = False
            if persist:
                try:
                    self.db.update_node(node)
                except Exception:
                    pass
            count += 1
        return count

    def toggle_collapse(self, node_id: str) -> bool:
        """Collapse/expand a branch in Mind Map view. Returns new state."""
        if node_id in self.collapsed:
            self.collapsed.discard(node_id)
            return False
        kids = self.children_map.get(node_id, [])
        if not kids:
            return False
        self.collapsed.add(node_id)
        return True

    def collapse_all(self):
        self.collapsed = {nid for nid, kids in self.children_map.items() if kids}
        self.refresh()

    def expand_all(self):
        self.collapsed = set()
        self.refresh()

    def is_drag_active(self) -> bool:
        """True while the user is dragging a node with the mouse held.

        gui.py asks this before any refit/reload: both rebuild the
        view or the scene and must wait until the drag ends.
        """
        return self._node_drag_active

    # -- data ---------------------------------------------------------------
    def refresh(self):
        # Never destroy the scene items while a node drag is in
        # progress: refresh() clear()s the scene, which deletes the
        # item under the cursor — the drag dies and the node snaps
        # back to its last saved position. Defer it; the release
        # handler flushes it (see mouseReleaseEvent).
        if self._node_drag_active:
            self._refresh_pending = True
            return
        self.cancel_drag_connect()
        self.clear()
        self.node_items = {}
        self.edge_items = []
        validation = self.db.validate()
        self.bad_ids = {n["id"] for n in validation["orphan_nodes"]}
        self.bad_ids |= {n["id"] for n in validation["invalid_paths"]}
        nodes = self.db.list_nodes()
        if self.view_mode == "mindmap":
            placed = self.layout_tree(nodes)
            visible_ids = {n.id for n, _x, _y in placed}
            for node, x, y in placed:
                # Free dragging: the tree layout is only the *default*.
                # A node the user dragged by hand (pos_manual) keeps its
                # stored x/y — the layout must never silently snap it
                # back on refresh, collapse/expand, or reload.
                if not node.pos_manual:
                    node.x, node.y = float(x), float(y)
            nodes = [n for n in nodes if n.id in visible_ids]
        elif nodes:
            # Graph mode: de-overlap degenerate stored positions (several
            # nodes stacked on the same spot, e.g. all created at 0,0).
            # Hand-placed nodes are exempt — stacking them was the
            # user's choice, so only auto nodes are re-laid out.
            spots: dict[tuple, list] = defaultdict(list)
            for n in nodes:
                spots[(round(n.x), round(n.y))].append(n)
            stacked_auto = [n for v in spots.values() if len(v) > 1
                            for n in v if not n.pos_manual]
            if stacked_auto:
                self.apply_tree_layout(persist=True,
                                       only_ids={n.id for n in stacked_auto},
                                       clear_manual=False)
                nodes = self.db.list_nodes()
        for node in nodes:
            item = NodeItem(node, self)
            self.addItem(item)
            self.node_items[node.id] = item
        # Collapse badges (Mind Map only, branch nodes).
        if self.view_mode == "mindmap":
            for nid, item in self.node_items.items():
                if self.children_map.get(nid):
                    item.set_collapse_badge(nid in self.collapsed)
        for edge in self.db.list_edges():
            a = self.node_items.get(edge.from_id)
            b = self.node_items.get(edge.to_id)
            if not a or not b:
                continue
            ei = EdgeItem(edge, a, b)
            self.addItem(ei)
            label, bg = ei.update_pos()
            self.addItem(bg)
            self.addItem(label)
            self.edge_items.append(ei)
        self._update_scene_rect()
        if self.on_scene_changed:
            self.on_scene_changed()

    # -- drag-to-connect ------------------------------------------------------
    def _item_at(self, scene_pos):
        if not self.views():
            return None
        return self.itemAt(scene_pos, self.views()[0].transform())

    def _node_item_at(self, scene_pos):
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
        line.setPen(QPen(QColor(COLORS["accent"]), 2, Qt.DashLine))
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
        for ei in self.edge_items:
            ei.update_pos()
        # Free dragging must work in every direction: grow the scene
        # rect as a node moves outward, or the view could not scroll to
        # a node dragged past the previous content bounds. The margins
        # are viewport-sized (see _pan_margins), so the pan range stays
        # usable in both axes at any zoom.
        self._update_scene_rect()
        if self.on_scene_changed:
            self.on_scene_changed()
        self._move_commit_timer.start()

    def commit_pending_moves(self):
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
        item = self._node_item_at(event.scenePos())
        if item is not None and self.view_mode == "mindmap":
            # XMind: double-click a branch collapses / expands it.
            if self.children_map.get(item.node_id):
                self.toggle_collapse(item.node_id)
                self.refresh()
                return
        if item is None and self.on_empty_double_click:
            self.on_empty_double_click(event.scenePos())
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        port = self._port_at(event.scenePos())
        if port is not None:
            self.start_drag_connect(port.node_id, event.scenePos())
            return
        super().mousePressEvent(event)
        # A press on a node starts a node drag (the scene's mouse
        # grabber is the NodeItem itself, even for presses on its
        # title text). While it is held, refresh() is deferred and
        # gui.py defers refits/reloads — see refresh() and
        # mouseReleaseEvent. A press on empty canvas grabs nothing.
        grabber = self.mouseGrabberItem()
        while grabber is not None and not isinstance(grabber, NodeItem):
            grabber = grabber.parentItem()
        self._node_drag_active = grabber is not None
        selected = self.selectedItems()
        if selected and isinstance(selected[0], NodeItem):
            nid = selected[0].node_id
            if self.pending_connect_from and self.pending_connect_from != nid:
                src = self.pending_connect_from
                self.pending_connect_from = None
                if self.on_node_selected:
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
        was_dragging = self._node_drag_active
        super().mouseReleaseEvent(event)
        self.commit_pending_moves()
        if was_dragging:
            self._node_drag_active = False
            # Flush a refresh that was deferred mid-drag (the DB now
            # holds the final position, so the rebuilt item lands
            # exactly where the drag ended), then let the GUI run
            # anything else it deferred (pending refit / reload).
            if self._refresh_pending:
                self._refresh_pending = False
                self.refresh()
            if self.on_drag_finished is not None:
                self.on_drag_finished()


class GraphView(QGraphicsView):
    """Canvas view with XMind-style keyboard/mouse navigation.

    Callbacks are plain attributes set by gui.py (same pattern as
    GraphScene): on_navigate(direction), on_create_child(),
    on_edit_title(), on_delete_selected(), on_clear_selection(),
    on_zoom_factor(factor), on_fit(), on_zoom_to_selection().
    Everything here only fires when the canvas itself has keyboard
    focus, so typing in the search box or the Inspector is unaffected
    (Delete in a text field still deletes a character, arrows still
    move the text cursor).
    """

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        # ClickFocus, not StrongFocus: Qt intercepts Tab for focus
        # traversal on widgets with TabFocus, so Tab would move the
        # focus instead of reaching keyPressEvent (where Tab creates a
        # child). Clicking the canvas or setFocus() still focuses it.
        self.setFocusPolicy(Qt.ClickFocus)
        self.on_navigate = None
        self.on_create_child = None
        self.on_edit_title = None
        self.on_delete_selected = None
        self.on_clear_selection = None
        self.on_zoom_factor = None
        self.on_fit = None
        self.on_zoom_to_selection = None
        self._space_pan = False
        self._space_dragging = False
        self._mid_pan = False
        self._pan_last = None

    def _call(self, name, *args):
        cb = getattr(self, name, None)
        if cb is not None:
            cb(*args)

    def event(self, event):
        # Qt intercepts Tab for focus traversal inside QWidget::event(),
        # so a Tab press never reaches keyPressEvent — catch it here
        # first and route it to the same handler as the other keys.
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Tab:
            self.keyPressEvent(event)
            return True
        return super().event(event)

    def _pan_by(self, delta):
        """Scroll the view by a viewport-pixel delta (grab-and-drag).

        Shared by middle-drag and Space+drag: the content follows the
        cursor, so the scrollbar values move against the drag. This is
        scrollbar-based, so it only works because the scene rect
        carries viewport-sized margins (see _pan_margins) — without
        them one axis would have a zero range and not move.
        """
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - delta.x())
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - delta.y())

    def resizeEvent(self, event):
        # The pan margins are viewport-sized (scene._pan_margins), so a
        # resize changes them: refresh them here, before the debounced
        # MainWindow refit runs, so the pan range is never stale.
        super().resizeEvent(event)
        try:
            self.scene()._update_scene_rect()
        except Exception:
            pass

    # -- keyboard -------------------------------------------------------------
    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Space and not event.isAutoRepeat():
            # Space+drag pans (Figma/XMind style). The pan is handled
            # manually in mousePress/Move/Release below, exactly like
            # middle-drag — NOT via Qt's ScrollHandDrag mode: in that
            # mode a press on a node still reaches the scene, selects
            # the node (popping the Inspector and shrinking the
            # viewport) and grabs it, so the drag pans nothing.
            self._space_pan = True
            # Fresh pan range for this gesture (a zoom/resize since the
            # last one changes the viewport-sized margins).
            try:
                self.scene()._update_scene_rect()
            except Exception:
                pass
            event.accept()
            return
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            self._call("on_navigate", {
                Qt.Key_Left: "left", Qt.Key_Right: "right",
                Qt.Key_Up: "up", Qt.Key_Down: "down"}[key])
            event.accept()
            return
        if key == Qt.Key_Tab:
            self._call("on_create_child")
            event.accept()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._call("on_edit_title")
            event.accept()
            return
        if key == Qt.Key_Delete:
            self._call("on_delete_selected")
            event.accept()
            return
        if key == Qt.Key_Escape:
            self._call("on_clear_selection")
            event.accept()
            return
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            self._call("on_zoom_factor", 1.25)
            event.accept()
            return
        if key == Qt.Key_Minus:
            self._call("on_zoom_factor", 0.8)
            event.accept()
            return
        if key == Qt.Key_0:
            self._call("on_fit")
            event.accept()
            return
        if key == Qt.Key_F:
            self._call("on_zoom_to_selection")
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Space and not event.isAutoRepeat() and self._space_pan:
            self._space_pan = False
            # A drag already in progress keeps panning until the mouse
            # is released (Figma-style); only a NEW press needs Space.
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        # Space released outside the view (or focus moved away) must
        # never leave a half-started pan behind.
        if self._space_pan or self._space_dragging:
            self._space_pan = False
            self._space_dragging = False
            self._pan_last = None
            if not self._mid_pan:
                self.unsetCursor()
        super().focusOutEvent(event)

    # -- wheel zoom -----------------------------------------------------------
    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            # Ctrl+wheel zooms around the cursor; plain wheel keeps the
            # default behaviour (vertical scroll). The anchor is only
            # switched for this one zoom, so button/keyboard zooms
            # stay centred on the view.
            self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
            factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
            self._call("on_zoom_factor", factor)
            self.setTransformationAnchor(QGraphicsView.AnchorViewCenter)
            event.accept()
            return
        super().wheelEvent(event)

    # -- middle-mouse pan -----------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            # Fresh pan range for this gesture: the margins are
            # viewport-sized, so a zoom/resize since the last pan
            # changes them — without this, a vertical drag after
            # zooming in would hit a zero scrollbar range and not move.
            try:
                self.scene()._update_scene_rect()
            except Exception:
                pass
            self._mid_pan = True
            self._pan_last = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._space_pan:
            # Space+drag starts here (handled manually, like
            # middle-drag): the press must NOT reach the scene, or it
            # would select/drag the node under the cursor instead of
            # panning — and popping the Inspector would shrink the
            # viewport mid-gesture.
            self._space_dragging = True
            self._pan_last = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._mid_pan or self._space_dragging) and self._pan_last is not None:
            delta = event.position().toPoint() - self._pan_last
            self._pan_last = event.position().toPoint()
            self._pan_by(delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MiddleButton and self._mid_pan:
            self._mid_pan = False
            if not self._space_dragging:
                self._pan_last = None
            if not self._space_dragging:
                self.unsetCursor()
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._space_dragging:
            self._space_dragging = False
            if not self._mid_pan:
                self._pan_last = None
            if not self._mid_pan:
                self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)
