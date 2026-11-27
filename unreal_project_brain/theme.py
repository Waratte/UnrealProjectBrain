"""Dark theme for the GUI. Single source of truth for colours."""
from __future__ import annotations

COLORS = {
    "bg": "#121417",
    "panel": "#1A1D21",
    "panel2": "#23272E",
    "node": "#23272E",
    "border": "#2E333B",
    "text": "#E8EAED",
    "secondary": "#9AA0A6",
    "accent": "#7C5CFF",
    "error": "#E74C3C",
    "ok": "#27AE60",
}

STYLESHEET = """
QMainWindow, QWidget { background-color: #121417; color: #E8EAED; font-family: "Segoe UI", "Inter", sans-serif; font-size: 13px; }
QDockWidget { background-color: #1A1D21; color: #E8EAED; }
QDockWidget::title { background-color: #1A1D21; padding: 6px; }
QTreeWidget, QListWidget, QTableWidget { background-color: #1A1D21; color: #E8EAED; border: 1px solid #2E333B; alternate-background-color: #23272E; font-size: 12px; }
QTreeWidget::item, QListWidget::item { padding: 3px 4px; }
QTreeWidget::item:selected, QListWidget::item:selected { background-color: #7C5CFF; color: white; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox { background-color: #23272E; color: #E8EAED; border: 1px solid #2E333B; border-radius: 6px; padding: 5px; }
QComboBox QAbstractItemView { background-color: #23272E; color: #E8EAED; selection-background-color: #7C5CFF; }
QPushButton { background-color: #23272E; color: #E8EAED; border: 1px solid #2E333B; border-radius: 6px; padding: 5px 10px; }
QPushButton:hover { border-color: #7C5CFF; }
QPushButton:pressed { background-color: #7C5CFF; color: white; }
QPushButton:checked { background-color: #7C5CFF; color: white; border-color: #7C5CFF; }
QToolBar { background-color: #1A1D21; border: none; spacing: 6px; padding: 4px; }
QMenuBar { background-color: #1A1D21; color: #E8EAED; }
QMenuBar::item:selected { background-color: #7C5CFF; }
QMenu { background-color: #1A1D21; color: #E8EAED; border: 1px solid #2E333B; }
QMenu::item:selected { background-color: #7C5CFF; }
QStatusBar { background-color: #1A1D21; color: #9AA0A6; }
QLabel { color: #E8EAED; }
QLabel#muted { color: #9AA0A6; }
QScrollBar:vertical { background: #1A1D21; width: 10px; }
QScrollBar::handle:vertical { background: #2E333B; border-radius: 5px; }
QGraphicsView { background-color: #121417; border: none; }
QHeaderView::section { background-color: #1A1D21; color: #E8EAED; border: 1px solid #2E333B; padding: 4px; }
"""


def apply_theme(app):
    app.setStyleSheet(STYLESHEET)
