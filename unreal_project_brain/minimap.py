"""Minimap: a small live overview of the canvas, bottom-right of the view.

A plain QWidget (not a second QGraphicsView, which proved fragile with
offscreen rendering). It paints one scaled rectangle per node, coloured
by node type, plus an accent rectangle for the main view's viewport.
Clicking or dragging on the minimap centres the main QGraphicsView on
that scene point. It never crashes offscreen: painting only uses the
scene's node items and the view's visible rect, both guarded for empty
scenes / zero sizes.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .canvas import NODE_H, NODE_W
from .models import NODE_COLORS
from .theme import COLORS


class MinimapWidget(QWidget):
    def __init__(self, view, scene, parent=None):
        super().__init__(parent)
        self.view = view
        self.scene = scene
        self.setFixedSize(200, 140)
        self.setToolTip("Minimap — click to centre the canvas on that point")
        self._dragging = False

    def set_view_size(self, view_w: int, view_h: int):
        """Scale the overlay with the canvas viewport.

        Was a fixed 200x140, which covered a large chunk of a small
        canvas. Now ~18% of the viewport width (120–220 px), keeping
        the 200:140 aspect ratio.
        """
        mw = max(120, min(220, int(view_w * 0.18)))
        mh = max(84, min(154, int(mw * 0.7)))
        if self.width() != mw or self.height() != mh:
            self.setFixedSize(mw, mh)

    # -- geometry -----------------------------------------------------------
    def _bounds(self) -> QRectF:
        """Scene-space bounding rect of all nodes (with padding)."""
        items = list(self.scene.node_items.values()) if hasattr(self.scene, "node_items") else []
        if not items:
            return QRectF(-200, -200, 400, 400)
        rect = None
        for it in items:
            r = QRectF(it.scenePos().x(), it.scenePos().y(), NODE_W, NODE_H)
            rect = r if rect is None else rect.united(r)
        return rect.adjusted(-40, -40, 40, 40)

    def _transform(self):
        """Return (scale, offset_x, offset_y, bounds) mapping scene -> widget."""
        bounds = self._bounds()
        if bounds.width() <= 0 or bounds.height() <= 0:
            return 1.0, 0.0, 0.0, bounds
        scale = min(self.width() / bounds.width(), self.height() / bounds.height())
        # Centre the bounds in the widget.
        ox = (self.width() - bounds.width() * scale) / 2 - bounds.x() * scale
        oy = (self.height() - bounds.height() * scale) / 2 - bounds.y() * scale
        return scale, ox, oy, bounds

    def scene_pos_for_point(self, point: QPoint) -> QPointF:
        """Widget point -> scene point (used by clicks and by the tests)."""
        scale, ox, oy, _bounds = self._transform()
        if scale == 0:
            return QPointF(0, 0)
        return QPointF((point.x() - ox) / scale, (point.y() - oy) / scale)

    def widget_rect_for_scene_rect(self, rect: QRectF):
        scale, ox, oy, _bounds = self._transform()
        return QRectF(rect.x() * scale + ox, rect.y() * scale + oy,
                      rect.width() * scale, rect.height() * scale)

    # -- painting -------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(COLORS["panel"]))
        scale, ox, oy, _bounds = self._transform()
        # Node rectangles, coloured by type.
        for node_id, item in list(getattr(self.scene, "node_items", {}).items()):
            node = getattr(item, "node", None)
            colour = NODE_COLORS.get(getattr(node, "type", ""), NODE_COLORS["System"])
            r = QRectF(item.scenePos().x() * scale + ox, item.scenePos().y() * scale + oy,
                       NODE_W * scale, NODE_H * scale)
            painter.fillRect(r, QColor(colour))
        # Viewport rectangle (what the main view currently shows):
        # a soft accent fill so it reads as a window, plus a crisp
        # accent outline.
        try:
            vp = self.view.mapToScene(self.view.viewport().rect())
            vp_rect = vp.boundingRect()
            r = self.widget_rect_for_scene_rect(vp_rect)
            fill = QColor(COLORS["accent"])
            fill.setAlpha(30)
            painter.fillRect(r, fill)
            painter.setPen(QPen(QColor(COLORS["accent"]), 2))
            painter.drawRect(r)
        except Exception:
            pass
        painter.setPen(QPen(QColor(COLORS["border"]), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    # -- interaction ----------------------------------------------------------
    def _centre_on_point(self, point: QPoint):
        if self.view is None:
            return
        self.view.centerOn(self.scene_pos_for_point(point))
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._centre_on_point(event.position().toPoint())

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._centre_on_point(event.position().toPoint())

    def mouseReleaseEvent(self, event):
        self._dragging = False
