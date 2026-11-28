"""Dark theme for the GUI. Single source of truth for colours.

Palette (dark, but rich — XMind / Obsidian / Linear style):
- One primary accent (violet) for selection and focus, one warm
  secondary accent (amber) for highlights and "go" actions.
- Every node type, relation and status has its own distinct colour,
  all bright enough to read on the dark card background (WCAG-AA,
  see tests/test_theme.py). Bright accent is for borders and text
  only — white text sits on the deeper ``accent_fill`` (5.4:1).
- The stylesheet is built from COLORS via string.Template, so a
  colour lives in exactly one place.
"""
from __future__ import annotations

from string import Template

COLORS = {
    "bg": "#101215",          # app background (behind everything)
    "canvas": "#15181D",      # node-graph canvas (+ dot grid, see canvas.py)
    "panel": "#1B1E24",       # docks, toolbar, menus, status bar
    "panel2": "#262B33",      # inputs, buttons, board cards
    "panel3": "#2E3440",      # hover raised surface
    "node": "#22262E",        # node card fill
    "node_hover": "#292E38",  # node card fill while hovered
    "border": "#343A45",      # hairlines, input borders
    "border_strong": "#4A5262",  # hover borders, scroll handles
    "text": "#EDF0F3",
    "secondary": "#A8B0BB",
    "muted": "#8A919E",
    "accent": "#8B7CFF",      # bright violet — borders, text, focus
    "accent_hover": "#A294FF",
    "accent_fill": "#6C4FE3",  # deep violet — filled buttons (white text: 5.4:1)
    "accent2": "#FFB454",     # warm amber — secondary accent
    "ok": "#3ECF8E",
    "warn": "#F5B544",
    "error": "#F26D5B",
    "info": "#5EA8EF",
}

_STYLESHEET_TMPL = Template("""
QMainWindow, QWidget { background-color: $bg; color: $text; font-family: "Segoe UI", "Inter", sans-serif; font-size: 13px; }
QDockWidget { background-color: $panel; color: $text; }
QDockWidget::title { background-color: $panel; padding: 8px 10px; border-bottom: 1px solid $border; font-weight: 600; }
QTreeWidget, QListWidget, QTableWidget { background-color: $panel; color: $text; border: 1px solid $border; border-radius: 8px; alternate-background-color: $panel2; font-size: 12px; }
QTreeWidget::item, QListWidget::item { padding: 5px 6px; border-radius: 4px; }
QTreeWidget::item:hover, QListWidget::item:hover { background-color: $panel2; }
QTreeWidget::item:selected, QListWidget::item:selected { background-color: $accent_fill; color: white; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox { background-color: $panel2; color: $text; border: 1px solid $border; border-radius: 8px; padding: 6px 8px; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border: 1px solid $accent; background-color: $panel3; }
QComboBox QAbstractItemView { background-color: $panel2; color: $text; selection-background-color: $accent_fill; border: 1px solid $border; }
QPushButton { background-color: $panel2; color: $text; border: 1px solid $border; border-radius: 8px; padding: 6px 12px; }
QPushButton:hover { background-color: $panel3; border-color: $accent; }
QPushButton:pressed { background-color: $accent_fill; color: white; }
QPushButton:checked { background-color: $accent_fill; color: white; border-color: $accent_fill; }
QPushButton:disabled { color: $muted; border-color: $border; }
QPushButton#primary { background-color: $accent_fill; color: white; border-color: $accent_fill; font-weight: 600; }
QPushButton#primary:hover { background-color: $accent; border-color: $accent; }
QPushButton#danger { background-color: transparent; color: $error; border: 1px solid $error; }
QPushButton#danger:hover { background-color: $error; color: white; }
QToolBar { background-color: $panel; border: none; border-bottom: 1px solid $border; spacing: 6px; padding: 6px; }
QMenuBar { background-color: $panel; color: $text; }
QMenuBar::item:selected { background-color: $accent_fill; color: white; }
QMenu { background-color: $panel; color: $text; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 4px; }
QMenu::item:selected { background-color: $accent_fill; color: white; }
QStatusBar { background-color: $panel; color: $secondary; border-top: 1px solid $border; padding: 3px 6px; }
QLabel { color: $text; }
QLabel#muted { color: $muted; }
QLabel#section { color: $secondary; font-weight: 600; }
QToolTip { background-color: $panel2; color: $text; border: 1px solid $border; padding: 4px 8px; border-radius: 6px; }
QScrollBar:vertical { background: $panel; width: 12px; margin: 0; }
QScrollBar:horizontal { background: $panel; height: 12px; margin: 0; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background: $border_strong; border-radius: 6px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: $accent; }
QScrollBar::add-line, QScrollBar::sub-line { background: none; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QGraphicsView { background-color: $canvas; border: none; }
QHeaderView::section { background-color: $panel; color: $text; border: 1px solid $border; padding: 4px; }
QSplitter::handle { background-color: $border; }
QSplitter::handle:hover { background-color: $accent; }
""")

STYLESHEET = _STYLESHEET_TMPL.substitute(COLORS)


def mix_color(fg: str, bg: str, weight: float) -> str:
    """Blend ``weight`` of fg over bg (0..1) and return a hex colour.

    Used for tinted surfaces, e.g. an edge-label pill in the
    relation's colour darkened onto the panel.
    """
    def _ch(i: int) -> int:
        f = int(fg[i:i + 2], 16)
        b = int(bg[i:i + 2], 16)
        return round(f * weight + b * (1 - weight))

    fg = fg.lstrip("#")
    bg = bg.lstrip("#")
    return "#%02X%02X%02X" % (_ch(0), _ch(2), _ch(4))


def apply_theme(app):
    app.setStyleSheet(STYLESHEET)
