"""GUI app for Unreal Project Brain — dark, visual, simple.

One workspace, three views of the same SQLite data:
Mind Map / Node Graph (canvas) and Board (Kanban).
No AI, no LLM, no Unreal connection in this app.

Security fixes (v2):
- H3: _open_db validates the new file BEFORE closing the old DB.
- H4: auto-backup snapshot before delete node / New Project; New Project
  keeps snapshots; node deletion can be undone (Ctrl+Z, in-memory).
- H5: exports confirm overwrite, catch OSError, check pix.save().
- H6: .uproject auto-import runs in a QThread worker with status-bar
  progress instead of blocking the GUI; malformed .uproject warnings
  are shown in the status bar (M11).
- M5: inspector QTextEdits autosave on textChanged with a 500 ms debounce.
- M8: board drops resolve the dragged card from the drag source, so
  dropping on an empty column moves the dragged card.
- M9: logging + sqlite3.Error caught at the DB boundary in GUI slots.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QBrush, QColor, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDockWidget, QFileDialog, QGraphicsView,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QFrame, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QStackedWidget, QTextEdit, QToolBar, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .canvas import NODE_H, NODE_W, GraphScene, GraphView
from .db import ProjectDB, seed_mainmenu, validate_db_file
from .icon import get_app_icon
from .logging_setup import get_logger
from .minimap import MinimapWidget
from .models import NODE_COLORS, NODE_TYPES, RELATIONS, STATUSES, STATUS_COLORS, Edge, Node, now_iso
from .theme import COLORS, apply_theme

logger = get_logger("gui")

TEMPLATES = {
    "Map": ("Content/Maps/NewMap", "To Build"),
    "Blueprint": ("Content/Blueprints/BP_New", "To Build"),
    "Widget": ("Content/Blueprints/UI/WBP_New", "To Build"),
    "GameMode": ("Content/Blueprints/System/BP_NewGameMode", "To Build"),
    "Character": ("Content/Blueprints/Player/BP_NewCharacter", "To Build"),
    "System": ("Content/Blueprints/System/NewSystem", "Idea"),
}

# Shown by Help → Keyboard shortcuts… — keep in sync with GraphView
# (canvas.py) and _search_cycle/_navigate below.
SHORTCUTS_TEXT = """Move between nodes (XMind-style tree navigation):
  →  first child (or next sibling when there is no child)
  ←  parent
  ↑ / ↓  previous / next sibling

Edit the structure:
  Tab  create a child of the selected node (and edit its name)
  Enter  edit the selected node's title
  Delete  delete the selected node (asks first, Ctrl+Z undoes it)
  Esc  clear the selection

Pan and zoom:
  Space + drag  pan the canvas (or middle-mouse drag)
  Ctrl + mouse wheel  zoom around the cursor
  + / -  zoom in / out
  0  fit the whole graph
  F  zoom to the selected node (also Ctrl+Shift+F)

Search:
  Ctrl+F  focus the search box
  Enter  next match, Shift+Enter  previous match
  Esc  close the search and return to the canvas

Mouse:
  Drag a node  move it freely in any direction (its position is
    saved; only Auto Layout puts it back on the tree)
  Click a node in the Project tree  centre it on the canvas
  Click / drag the minimap  jump the main view to that area
  Double-click a branch  collapse / expand it (Mind Map)
  Drag from a node's purple port  connect it to another node
  Double-click empty canvas  create a node there
"""


class AutoImportWorker(QObject):
    """Runs db.auto_import_from_unreal off the GUI thread (H6).

    Owns its own ProjectDB connection (created in the worker thread) so
    the GUI thread's connection is never touched from another thread.
    Signals: progress(done, total, name), finished(result dict), error(str).
    """

    progress = Signal(int, int, str)
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, db_path, uproject_path):
        super().__init__()
        self.db_path = db_path
        self.uproject_path = uproject_path

    @Slot()
    def run(self):
        db = None
        try:
            db = ProjectDB(self.db_path)
            result = db.auto_import_from_unreal(
                self.uproject_path,
                progress_cb=lambda done, total, name: self.progress.emit(done, total, name))
            self.finished.emit(result)
        except Exception as exc:  # noqa: BLE001 - surfaced to the GUI as a message
            logger.exception("Auto-import failed")
            self.error.emit(str(exc))
        finally:
            if db is not None:
                db.close()


class BoardList(QListWidget):
    """One Kanban column. Dropping a card here moves that node to this status."""

    # BoardList that most recently started a drag (set in startDrag).
    # Fallback when a drop event arrives without a source (some platforms /
    # offscreen), so the dragged card can still be resolved.
    _last_drag_source: "BoardList | None" = None

    def __init__(self, status, on_moved):
        super().__init__()
        self.status = status
        self._on_moved = on_moved
        self._dragged_id: str | None = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QListWidget.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)

    def startDrag(self, supportedActions):
        # M8: remember WHICH card started the drag now — by drop time the
        # target list's currentItem() is the wrong item (or None on an
        # empty column), so it cannot be used to identify the dragged card.
        item = self.currentItem()
        self._dragged_id = item.data(Qt.UserRole) if item else None
        BoardList._last_drag_source = self
        super().startDrag(supportedActions)

    def dropEvent(self, event):
        # M8: resolve the dragged node from the drag source, not from
        # this (target) list's currentItem(). Dropping on an empty column
        # must still move the dragged card.
        node_id = None
        src = None
        try:
            src = event.source()
        except Exception:
            src = None
        if not isinstance(src, BoardList):
            src = BoardList._last_drag_source
        if isinstance(src, BoardList):
            node_id = src._dragged_id
            if node_id is None:
                src_item = src.currentItem()
                node_id = src_item.data(Qt.UserRole) if src_item else None
        if isinstance(event, QDropEvent):
            super().dropEvent(event)
        if isinstance(src, BoardList):
            src._dragged_id = None
            if src is BoardList._last_drag_source:
                BoardList._last_drag_source = None
        if node_id:
            self._on_moved(node_id, self.status)


class MainWindow(QMainWindow):
    def __init__(self, db_path=None):
        super().__init__()
        self.db = ProjectDB(db_path)
        if not self.db.list_nodes():
            seed_mainmenu(self.db)
        self.setWindowTitle("Unreal Project Brain")
        self.resize(1280, 800)
        # Responsive layout: the window must adapt when resized, never
        # clip the canvas or the panels. Minimum keeps every view usable.
        self.setMinimumSize(760, 540)
        # _fit_mode: True while the canvas shows a fitted graph. A manual
        # zoom/pan clears it, so a later resize never yanks the user's view.
        self._fit_mode = True
        # Deferred while a node drag is in progress (scene.on_drag_finished
        # flushes them on release): a refit or a reload mid-drag changes
        # the view transform / rebuilds the scene and the dragged node
        # jumps — see _on_drag_finished.
        self._refit_pending = False
        self._reload_pending = False
        # Debounced resize handler (~150 ms): dragging a window edge must
        # not thrash layout/fit on every pixel.
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._on_resized)
        # App icon (assets/icon.png): failure-safe — a missing file must
        # never stop the window from opening.
        _icon = get_app_icon()
        if _icon is not None:
            self.setWindowIcon(_icon)
        self.selected_id: str | None = None
        # Search cycling state: the current query and its matches, so
        # Enter in the search box walks through them (see _search_cycle).
        self._search_query: str = ""
        self._search_hits: list[str] = []
        self._search_index: int = -1
        self._building_inspector = False
        self._last_deleted = None  # (node dict, [edge dicts]) for Undo Delete (H4)
        self._import_thread: QThread | None = None
        self._import_worker: AutoImportWorker | None = None
        self._setup_ui()
        self.refresh_all()
        self.set_view("graph")  # initial view only; refresh_all never resets it
        # v4: watch the shared DB file — the MCP/AI may change it while the
        # GUI is open. A 2 s timer checks the file signature (db + -wal +
        # -shm, since WAL writes land in -wal first); an external change
        # reloads the views without losing selection/view/zoom if possible.
        self._db_signature = self._db_file_signature()
        self._reloading = False
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(2000)
        self._watch_timer.timeout.connect(self.check_external_db_change)
        self._watch_timer.start()

    def _db_file_signature(self):
        """(mtime, size) of the DB file and its WAL/SHM sidecars, if any."""
        import os
        sig = []
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db.db_path) + suffix)
            try:
                st = os.stat(p)
                sig.append((suffix, st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((suffix, None, None))
        return tuple(sig)

    def check_external_db_change(self):
        """Reload the views if the DB file changed outside the GUI (v4).

        Public so tests can trigger it directly. Safe to call often:
        it returns immediately when nothing changed.
        """
        if getattr(self, "_reloading", False):
            return
        if getattr(self, "_import_thread", None) is not None \
                and self._import_thread.isRunning():
            return
        try:
            sig = self._db_file_signature()
        except Exception:
            return
        if sig == getattr(self, "_db_signature", None):
            return
        self._reload_from_disk()

    def _reload_from_disk(self):
        """Reopen the DB and refresh, preserving selection/view/zoom."""
        if getattr(self, "scene", None) is not None \
                and self.scene.is_drag_active():
            # A reload rebuilds the scene (refresh() clear()s it) and
            # destroys the item being dragged — the drag dies and the
            # node snaps back to its last saved position. Defer it;
            # _on_drag_finished runs it when the mouse is released.
            self._reload_pending = True
            return
        self._reloading = True
        try:
            selected_id = self.selected_id
            saved_transform = self.view.transform()
            db_path = self.db.db_path
            try:
                new_db = ProjectDB(db_path)
            except (sqlite3.Error, ValueError, FileNotFoundError) as exc:
                logger.error("External reload failed (keeping current DB): %s", exc)
                self.statusBar().showMessage(
                    f"Project file changed externally but could not be reloaded: {exc}")
                self._db_signature = self._db_file_signature()
                return
            self.db.close()
            self.db = new_db
            self.scene.db = self.db
            if selected_id and self.db.get_node(selected_id) is None:
                selected_id = None
                self.selected_id = None
                self.inspector_dock.hide()
            self.refresh_all()
            if selected_id:
                self.select_node(selected_id)
            # refresh_all does not touch the view transform; restore it
            # explicitly in case a view switch fitted the scene.
            self.view.setTransform(saved_transform)
            self._db_signature = self._db_file_signature()
            self.statusBar().showMessage("Project updated by AI — reloaded.")
            logger.info("Reloaded project from disk after external change")
        finally:
            self._reloading = False

    # -- DB boundary guard (M9) ----------------------------------------------
    @contextmanager
    def _db_guard(self, action="Database operation"):
        try:
            yield
        except sqlite3.Error as exc:
            logger.error("%s failed: %s", action, exc, exc_info=True)
            QMessageBox.critical(self, "Database error", f"{action} failed: {exc}")
        except (ValueError, FileNotFoundError) as exc:
            logger.error("%s failed: %s", action, exc)
            QMessageBox.warning(self, "Invalid data", str(exc))

    # -- UI construction ------------------------------------------------------
    @staticmethod
    def _vline():
        """Thin vertical separator for the toolbar row."""
        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        line.setFrameShadow(QFrame.Sunken)
        return line

    def _setup_ui(self):
        # Top toolbar: view switcher + search + zoom.
        # Responsive: the buttons live in one row inside a horizontal
        # QScrollArea, so at narrow window widths they scroll instead
        # of being clipped off the edge (a plain QToolBar just cuts
        # widgets that no longer fit).
        toolbar = QToolBar("Views")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        self.addToolBar(toolbar)
        bar_scroll = QScrollArea()
        bar_scroll.setWidgetResizable(True)
        bar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        bar_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bar_scroll.setFixedHeight(46)
        bar_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bar_scroll.setFrameShape(QScrollArea.NoFrame)
        self.toolbar_scroll = bar_scroll
        bar_widget = QWidget()
        bar_layout = QHBoxLayout(bar_widget)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(6)
        self.view_buttons = {}
        for label, mode in (("Mind Map", "mindmap"), ("Node Graph", "graph"), ("Board", "board")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _c, m=mode: self.set_view(m))
            bar_layout.addWidget(btn)
            self.view_buttons[mode] = btn
        bar_layout.addWidget(self._vline())
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search  (Ctrl+F)")
        self.search_box.setMaximumWidth(220)
        # Search keys are handled in eventFilter (Enter = next match,
        # Shift+Enter = previous, Esc = back to the canvas), so no
        # returnPressed connection — the filter consumes Return first.
        self.search_box.installEventFilter(self)
        bar_layout.addWidget(self.search_box)
        bar_layout.addWidget(self._vline())
        for label, tip, fn in (("Zoom -", "Zoom out  (-)", lambda: self._zoom(0.8)),
                               ("Zoom +", "Zoom in  (+)", lambda: self._zoom(1.25)),
                               ("Fit", "Fit the whole graph  (0)", self._fit_view),
                               ("100%", "100% zoom", lambda: self._zoom_100(set_focus=True))):
            btn = QPushButton(label)
            btn.setToolTip(tip)
            btn.clicked.connect(fn)
            bar_layout.addWidget(btn)
        zoom_sel_btn = QPushButton("Zoom to selection")
        zoom_sel_btn.setToolTip("Centre and zoom to the selected node  (F / Ctrl+Shift+F)")
        zoom_sel_btn.clicked.connect(self._zoom_to_selection)
        bar_layout.addWidget(zoom_sel_btn)
        bar_layout.addWidget(self._vline())
        # XMind-style actions: tidy the whole map, collapse/expand branches.
        for label, fn in (("Auto Layout", self._auto_layout),
                          ("Collapse all", self._collapse_all),
                          ("Expand all", self._expand_all)):
            btn = QPushButton(label)
            btn.clicked.connect(fn)
            bar_layout.addWidget(btn)
        bar_layout.addStretch(1)
        bar_scroll.setWidget(bar_widget)
        toolbar.addWidget(bar_scroll)

        # Centre: canvas + board in a stacked widget
        self.scene = GraphScene(self.db)
        self.scene.on_node_selected = self._on_canvas_selected
        self.scene.on_empty_double_click = self._on_empty_double_click
        self.scene.on_node_moved_db = self._on_node_moved
        self.scene.on_drag_finished = self._on_drag_finished
        self.view = GraphView(self.scene)
        # XMind-style navigation (GraphView, canvas.py): keyboard moves
        # the selection through the tree, Tab adds a child, Enter edits
        # the title, Delete removes the node, Esc clears the selection.
        self.view.on_navigate = self._navigate
        self.view.on_create_child = self._create_child
        self.view.on_edit_title = self._edit_title
        self.view.on_delete_selected = self._delete_selected
        self.view.on_clear_selection = self._clear_selection
        self.view.on_zoom_factor = self._zoom
        self.view.on_fit = self._fit_view
        self.view.on_zoom_to_selection = self._zoom_to_selection
        self.view.setDragMode(QGraphicsView.RubberBandDrag)
        self.view.setRenderHint(self.view.renderHints())
        # Responsive: view resizes (e.g. a dock dragged wider) also
        # restart the debounced refit timer — see eventFilter.
        self.view.installEventFilter(self)

        # Minimap overlay: bottom-right of the canvas, live overview.
        self.minimap = MinimapWidget(self.view, self.scene)
        self.scene.on_scene_changed = self.minimap.update
        self.view.horizontalScrollBar().valueChanged.connect(self.minimap.update)
        self.view.verticalScrollBar().valueChanged.connect(self.minimap.update)
        canvas_container = QWidget()
        canvas_layout = QGridLayout(canvas_container)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        canvas_layout.addWidget(self.view, 0, 0)
        canvas_layout.addWidget(self.minimap, 0, 0, Qt.AlignBottom | Qt.AlignRight)
        self.canvas_container = canvas_container

        self.board_widget = QWidget()
        board_layout = QHBoxLayout(self.board_widget)
        board_layout.setContentsMargins(0, 0, 0, 0)
        self.board_lists: dict[str, BoardList] = {}
        for status in STATUSES:
            col = QVBoxLayout()
            # Column header: a dot in the status colour + the name, so
            # each workflow state reads at a glance (same palette as
            # the node status dots on the canvas).
            col.addWidget(QLabel(
                f"<span style='color:{STATUS_COLORS.get(status, COLORS['secondary'])}'>●</span> "
                f"<b>{status}</b>"))
            lst = BoardList(status, self._on_card_moved)
            lst.itemClicked.connect(lambda it: self.select_node(it.data(Qt.UserRole)))
            col.addWidget(lst)
            self.board_lists[status] = lst
            wrapper = QWidget()
            # Responsive: a column never crushes below 150 px — at narrow
            # widths the board scrolls horizontally instead.
            wrapper.setMinimumWidth(150)
            wrapper.setLayout(col)
            board_layout.addWidget(wrapper)

        # Board in a scroll area: columns keep their minimum width and
        # the board scrolls horizontally at narrow window sizes.
        self.board_scroll = QScrollArea()
        self.board_scroll.setWidgetResizable(True)
        self.board_scroll.setWidget(self.board_widget)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.canvas_container)  # 0 = canvas + minimap overlay
        self.stack.addWidget(self.board_scroll)  # 1 = board
        self.setCentralWidget(self.stack)

        # Left dock: folder tree + templates + validation.
        # Fixed narrow width (was ~530 px, a third of the window): the
        # template buttons in one row forced the dock wide, and the
        # validation list stole the tree's height.
        left = QDockWidget("Project", self)
        left.setMinimumWidth(220)
        left.setMaximumWidth(340)
        self.left_dock = left
        left_w = QWidget()
        left_l = QVBoxLayout(left_w)
        left_l.addWidget(QLabel("<b>Folder structure</b>"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemClicked.connect(self._on_tree_clicked)
        # itemActivated fires on double-click AND on Enter — keyboard
        # users get the same "centre the node" as mouse users.
        self.tree.itemActivated.connect(self._on_tree_clicked)
        left_l.addWidget(self.tree, 1)
        left_l.addWidget(QLabel("<b>Add node (1 click = create)</b>"))
        tpl_grid = QGridLayout()
        for i, t in enumerate(("Map", "Blueprint", "Widget", "GameMode", "Character", "System")):
            b = QPushButton(t)
            b.clicked.connect(lambda _c, typ=t: self.create_node_from_template(typ))
            tpl_grid.addWidget(b, i // 3, i % 3)
        left_l.addLayout(tpl_grid)
        left_l.addWidget(QLabel("<b>Validation</b>"))
        self.validation_list = QListWidget()
        self.validation_list.setMaximumHeight(170)
        left_l.addWidget(self.validation_list)
        left.setWidget(left_w)
        self.addDockWidget(Qt.LeftDockWidgetArea, left)

        # Right dock: inspector (hidden until a node is selected)
        self.inspector_dock = QDockWidget("Inspector", self)
        self.inspector_dock.setMinimumWidth(240)
        self.inspector_dock.setMaximumWidth(360)
        insp = QWidget()
        l = QVBoxLayout(insp)
        self.f_name = QLineEdit()
        self.f_path = QLineEdit()
        self.f_type = QComboBox()
        self.f_type.addItems(NODE_TYPES)
        self.f_status = QComboBox()
        self.f_status.addItems(STATUSES)
        self.f_tags = QLineEdit()
        self.f_purpose = QTextEdit()
        self.f_purpose.setMaximumHeight(70)
        self.f_notes = QTextEdit()
        self.f_notes.setMaximumHeight(70)
        self.f_extra = QTextEdit()
        self.f_extra.setMaximumHeight(90)
        self.f_extra.setPlaceholderText('Extra JSON, e.g. {"GameMode": "BP_MainMenuGameMode"}')
        for label, w in (("Name", self.f_name), ("Path", self.f_path),
                         ("Type", self.f_type), ("Status", self.f_status),
                         ("Tags (comma separated)", self.f_tags),
                         ("Purpose", self.f_purpose), ("Notes", self.f_notes),
                         ("Extra (JSON)", self.f_extra)):
            section_label = QLabel(label)
            section_label.setObjectName("section")
            l.addWidget(section_label)
            l.addWidget(w)
        self.connect_target = QComboBox()
        connect_label = QLabel("Connect to")
        connect_label.setObjectName("section")
        l.addWidget(connect_label)
        l.addWidget(self.connect_target)
        self.connect_rel = QComboBox()
        self.connect_rel.addItems(RELATIONS)
        l.addWidget(self.connect_rel)
        connect_btn = QPushButton("Connect (selected → target)")
        connect_btn.clicked.connect(self._connect_from_inspector)
        l.addWidget(connect_btn)
        hint = QLabel("Tip: drag from a node's purple port (right edge) onto another node to connect them, or click Connect, then click a node on the canvas.")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        l.addWidget(hint)
        # M5: inspector autosaves (debounced, see _schedule_inspector_save),
        # so this button is just "save right now".
        save_btn = QPushButton("Save now")
        save_btn.setObjectName("primary")
        self.save_btn = save_btn
        save_btn.setToolTip("Changes autosave as you type (500 ms after you stop typing).")
        save_btn.clicked.connect(self._save_inspector)
        l.addWidget(save_btn)
        del_btn = QPushButton("Delete node")
        del_btn.setObjectName("danger")
        self.del_btn = del_btn
        del_btn.clicked.connect(self._delete_selected)
        l.addWidget(del_btn)
        l.addStretch(1)
        # Responsive: the inspector scrolls vertically instead of
        # clipping its bottom buttons (Save/Delete) at small heights;
        # fields stretch to the panel width.
        self.inspector_scroll = QScrollArea()
        self.inspector_scroll.setWidgetResizable(True)
        self.inspector_scroll.setWidget(insp)
        self.inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.inspector_dock.setWidget(self.inspector_scroll)
        self.addDockWidget(Qt.RightDockWidgetArea, self.inspector_dock)
        self.inspector_dock.hide()
        for w in (self.f_name, self.f_path, self.f_tags, self.f_purpose, self.f_notes, self.f_extra):
            w.editingFinished.connect(self._save_inspector) if hasattr(w, "editingFinished") else None
        self.f_type.currentTextChanged.connect(self._save_inspector)
        self.f_status.currentTextChanged.connect(self._save_inspector)
        # M5: QTextEdit has no editingFinished — autosave on textChanged
        # with a 500 ms debounce so typing does not write on every keystroke.
        self._inspector_timer = QTimer(self)
        self._inspector_timer.setSingleShot(True)
        self._inspector_timer.setInterval(500)
        self._inspector_timer.timeout.connect(self._save_inspector)
        for w in (self.f_purpose, self.f_notes, self.f_extra):
            w.textChanged.connect(self._schedule_inspector_save)

        # Menu
        menu = self.menuBar()
        file_menu = menu.addMenu("File")
        self._undo_action = QAction("Undo Delete", self)
        self._undo_action.setShortcut(QKeySequence.Undo)
        self._undo_action.triggered.connect(self._undo_delete)
        self._undo_action.setEnabled(False)
        self.addAction(self._undo_action)
        for label, fn in (
            ("New Project (clear DB)", self._new_project),
            ("Open DB…", self._open_db),
            ("Save Snapshot…", self._save_snapshot),
            ("Restore Snapshot…", self._restore_snapshot),
            ("Import from Unreal (.uproject)…", self._import_unreal),
            ("Export JSON…", self._export_json),
            ("Export Markdown…", self._export_markdown),
            ("Export PNG of canvas…", self._export_png),
            ("Seed MainMenu example", self._seed),
        ):
            act = QAction(label, self)
            act.triggered.connect(fn)
            file_menu.addAction(act)
        file_menu.addSeparator()
        file_menu.addAction(self._undo_action)
        search_act = QAction("Find (Ctrl+F)", self)
        search_act.setShortcut(QKeySequence.Find)
        search_act.triggered.connect(lambda: self.search_box.setFocus())
        self.addAction(search_act)
        zoom_sel_act = QAction("Zoom to Selection", self)
        zoom_sel_act.setShortcut("Ctrl+Shift+F")
        zoom_sel_act.triggered.connect(self._zoom_to_selection)
        self.addAction(zoom_sel_act)
        # Help menu: the shortcuts are the discoverable part of
        # XMind-style navigation — a dialog beats a hidden README page.
        help_menu = menu.addMenu("Help")
        shortcuts_act = QAction("Keyboard shortcuts…", self)
        shortcuts_act.triggered.connect(self._show_shortcuts)
        help_menu.addAction(shortcuts_act)
        self.statusBar().showMessage(
            "Ready — double-click empty canvas to add a node. "
            "Arrows navigate, Tab adds a child, Ctrl+F searches, F zooms to selection.")

    # -- responsive layout ------------------------------------------------
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Debounced: dragging a window edge fires this on every pixel.
        if getattr(self, "_resize_timer", None) is not None:
            self._resize_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        # First show: the viewport now has a real size, so fit once.
        if getattr(self, "_resize_timer", None) is not None:
            self._resize_timer.start()

    def eventFilter(self, obj, event):
        # Search box keys: Enter walks the matches (Shift+Enter goes
        # back), Esc closes the search and returns focus to the canvas.
        # Returning True consumes the key, so QLineEdit never fires
        # returnPressed for it — one path handles Enter.
        if obj is getattr(self, "search_box", None) and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._search_cycle(-1 if event.modifiers() & Qt.ShiftModifier else 1)
                return True
            if key == Qt.Key_Escape:
                self.search_box.clear()
                self._search_query = ""
                self._search_hits = []
                self._search_index = -1
                self.view.setFocus()
                self.statusBar().showMessage("Search closed.")
                return True
        # The view can resize without the window resizing (a dock dragged
        # wider/narrower) — that also restarts the debounced refit.
        if obj is getattr(self, "view", None) and event.type() == QEvent.Resize:
            if getattr(self, "_resize_timer", None) is not None:
                self._resize_timer.start()
        return super().eventFilter(obj, event)

    def _on_resized(self):
        """Debounced (~150 ms) window/view resize handler.

        Keeps the layout proportional: docks get a share of the window
        width (clamped to their min/max), the minimap scales with the
        viewport, and a fitted graph is re-fitted so it stays fully
        visible at small sizes and uses the space at large ones. A
        manually zoomed/panned view (_fit_mode False) is never yanked.
        """
        if getattr(self, "stack", None) is None:
            return
        # Never refit (or move the docks) while a node drag is in
        # progress: _fit_view changes the view transform under the
        # cursor and the dragged node jumps to a different place
        # (measured: +437 px on an Inspector-open drag, +2975 px on a
        # window-resize drag). Defer it; _on_drag_finished runs it
        # when the mouse is released.
        if getattr(self, "scene", None) is not None \
                and self.scene.is_drag_active():
            self._refit_pending = True
            return
        # Docks: proportional share of the window width, clamped — but
        # only when the WINDOW width actually changed. A dock dragged
        # by hand resizes the view without resizing the window, and
        # must not be overridden 150 ms later.
        w = self.width()
        width_changed = w != getattr(self, "_last_resized_width", None)
        self._last_resized_width = w
        if width_changed:
            try:
                docks, sizes = [], []
                if getattr(self, "left_dock", None) is not None and not self.left_dock.isHidden():
                    docks.append(self.left_dock)
                    sizes.append(max(220, min(340, int(w * 0.22))))
                if getattr(self, "inspector_dock", None) is not None and not self.inspector_dock.isHidden():
                    docks.append(self.inspector_dock)
                    sizes.append(max(240, min(360, int(w * 0.24))))
                if docks:
                    self.resizeDocks(docks, sizes, Qt.Horizontal)
            except Exception:
                logger.exception("resizeDocks failed")
        # Minimap: scale with the canvas viewport.
        try:
            vp = self.view.viewport().size()
            self.minimap.set_view_size(vp.width(), vp.height())
        except Exception:
            logger.exception("minimap resize failed")
        # Re-fit a fitted graph; never touch a manually zoomed view.
        if self.stack.currentIndex() == 0 and getattr(self, "_fit_mode", False):
            self._fit_view()
        try:
            self.minimap.update()
        except Exception:
            pass

    def _on_drag_finished(self):
        """A node drag just ended: run what was deferred mid-drag.

        The scene already flushed a deferred refresh (with the final
        position committed) before calling this. Reload first — it
        rebuilds the views — then refit, so the fit uses the final
        viewport and content.
        """
        if getattr(self, "_reload_pending", False):
            self._reload_pending = False
            self._reload_from_disk()
        if getattr(self, "_refit_pending", False):
            self._refit_pending = False
            self._on_resized()

    # -- views ------------------------------------------------------------------
    def set_view(self, mode):
        for m, btn in self.view_buttons.items():
            btn.setChecked(m == mode)
        if mode == "board":
            self.stack.setCurrentIndex(1)
            self.minimap.hide()
            self._refresh_board()
        else:
            self.stack.setCurrentIndex(0)
            self.minimap.show()
            self.scene.view_mode = mode
            self.scene.refresh()
            self._fit_view()
        self.minimap.update()

    def _zoom(self, factor):
        # Clamp the zoom so nodes can never shrink to unreadable specks
        # or blow up off-screen. A manual zoom leaves fit mode: later
        # resizes must not yank the user's view back to a fit.
        self._fit_mode = False
        new_scale = self.view.transform().m11() * factor
        if new_scale < 0.2 or new_scale > 2.0:
            return
        self.view.scale(factor, factor)
        # The pan margins are viewport-sized (scene._pan_margins), so a
        # zoom changes them — refresh them now, or the next middle-drag
        # could hit a stale zero scrollbar range in one axis.
        self.scene._update_scene_rect()
        # Zoom buttons/keys/wheel are canvas actions: keep keyboard
        # focus on the canvas so arrows/Tab keep working afterwards.
        self.view.setFocus()

    def _zoom_100(self, set_focus=False):
        self._fit_mode = False
        self.view.resetTransform()
        # Margins before centerOn: the new scale changes the
        # viewport-sized margins, and centerOn clamps to the ranges
        # they give — stale margins would stop it centring.
        self.scene._update_scene_rect()
        self.view.centerOn(self.scene.content_rect().center())
        # Only the toolbar button passes set_focus=True: _fit_view also
        # calls this, and a debounced resize must never steal focus
        # from the search box or the Inspector mid-typing.
        if set_focus:
            self.view.setFocus()

    def _fit_view(self):
        """Fit the *content* (node cards), capped at 100% zoom.

        The old code fit the fixed 2400x1600 scene rect, which shrank
        the 220 px nodes to ~49 px on screen and made their labels
        unreadable — the bug in the user's screenshot.
        """
        rect = self.scene.content_rect()
        if rect.isNull():
            return
        self.view.fitInView(rect.adjusted(-40, -40, 40, 40), Qt.KeepAspectRatio)
        # Margins after the new scale (see _zoom): fit changes the
        # transform, so the viewport-sized pan margins change too.
        self.scene._update_scene_rect()
        if self.view.transform().m11() > 1.0:
            self._zoom_100()
        # Set AFTER _zoom_100: it clears fit mode (it is also the manual
        # "100%" button), but a fit that ends at 100% is still a fit —
        # later resizes must re-fit it.
        self._fit_mode = True

    def _auto_layout(self):
        """XMind tree layout, applied to the stored positions.

        Explicit action: it also clears every node's free-drag flag,
        so manually placed nodes return to the tree. Plain refreshes,
        resizes and reloads never do this.
        """
        with self._db_guard("Auto Layout"):
            self.scene.apply_tree_layout(persist=True)
            self.scene.refresh()
            self._refresh_tree()
            self._fit_view()
            self.statusBar().showMessage("Auto Layout applied — Game in the centre, branches left and right. Manual node positions were reset.")

    def _collapse_all(self):
        self.scene.collapse_all()
        self._fit_view()

    def _expand_all(self):
        self.scene.expand_all()
        self._fit_view()

    # -- XMind-style navigation ----------------------------------------------
    def _navigate(self, direction):
        """Arrow keys move the selection through the tree (GraphView).

        Right = first child (or next sibling when there is no child),
        Left = parent, Up/Down = previous/next sibling. With no
        selection, any arrow selects the Game root. The new selection
        is centred into view and the Inspector follows it.
        """
        root_id, children, parent, orphans = self.scene.build_tree(self.db.list_nodes())
        if not root_id:
            return
        cur = self.selected_id
        if cur is None or self.db.get_node(cur) is None:
            self.select_node(root_id, center=True)
            return
        par = parent.get(cur)
        if par is not None:
            sibs = list(children.get(par, []))
        elif cur == root_id:
            sibs = []
        else:  # orphan: siblings are the other orphans, by name
            sibs = sorted((n.id for n in orphans),
                          key=lambda nid: (self.db.get_node(nid) or Node(name="")).name)
        target = None
        if direction == "left":
            target = par
        elif direction == "right":
            kids = list(children.get(cur, []))
            if kids:
                target = kids[0]
            elif sibs:
                i = sibs.index(cur)
                target = sibs[i + 1] if i + 1 < len(sibs) else None
        elif direction in ("up", "down") and sibs:
            i = sibs.index(cur)
            j = i - 1 if direction == "up" else i + 1
            if 0 <= j < len(sibs):
                target = sibs[j]
        if target:
            self.select_node(target, center=True)

    def _create_child(self):
        """Tab: create a child of the selected node and edit its name."""
        parent = self.db.get_node(self.selected_id) if self.selected_id else None
        if parent is None:
            self.statusBar().showMessage(
                "Select a node first — Tab adds a child to the selected node.")
            return
        with self._db_guard("Create child node"):
            base = "NewNode"
            name, i = base, 2
            while self.db.get_node_by_name(name):
                name = f"{base}{i}"
                i += 1
            child = Node(name=name, type="System",
                         path="Content/Blueprints/System/NewNode", status="Idea",
                         purpose=f"Child of {parent.name} — edit me in the Inspector",
                         x=float(parent.x) + NODE_W + 90, y=float(parent.y))
            self.db.add_node(child)
            try:
                self.db.add_edge(Edge(from_id=parent.id, to_id=child.id, relation="Uses"))
            except ValueError:
                pass  # edge already exists — the node itself is new
            self.refresh_all()
            self.select_node(child.id, center=True)
            self._edit_title()
            self.statusBar().showMessage(
                f"Created child '{name}' of '{parent.name}' — type a name, Enter to save.")

    def _edit_title(self):
        """Enter: edit the selected node's title in the Inspector."""
        if not self.selected_id:
            return
        if self.inspector_dock.isHidden():
            self.select_node(self.selected_id)
        self.f_name.setFocus()
        self.f_name.selectAll()

    def _clear_selection(self):
        """Esc: clear the canvas selection and hide the Inspector."""
        self.scene.clearSelection()
        self.selected_id = None
        self.inspector_dock.hide()
        self.statusBar().showMessage("Selection cleared.")

    def _zoom_to_selection(self):
        """F / Ctrl+Shift+F: centre and zoom to the selected node."""
        item = self.scene.node_items.get(self.selected_id) if self.selected_id else None
        if item is None:
            self.statusBar().showMessage("Zoom to selection: select a node first.")
            return
        self._fit_mode = False
        rect = QRectF(item.scenePos().x(), item.scenePos().y(),
                      NODE_W, NODE_H).adjusted(-60, -60, 60, 60)
        self.view.fitInView(rect, Qt.KeepAspectRatio)
        scale = self.view.transform().m11()
        if scale > 2.0 or scale < 0.2:
            # fitInView can overshoot on a single 220x88 card — clamp
            # to the same 0.2–2.0 range as _zoom and re-centre.
            clamped = min(2.0, max(0.2, scale))
            self.view.resetTransform()
            self.view.scale(clamped, clamped)
            self.view.centerOn(item)
        # fitInView/scale changed the transform, so the viewport-sized
        # pan margins changed too (see _zoom).
        self.scene._update_scene_rect()
        self.view.setFocus()

    def _show_shortcuts(self):
        QMessageBox.information(self, "Keyboard shortcuts", SHORTCUTS_TEXT)

    # -- refresh ------------------------------------------------------------------
    def refresh_all(self):
        # NOTE: refresh must NOT reset the view mode or the zoom — the old
        # code called set_view("graph") here, so every save re-fit the
        # whole scene and threw away the user's zoom/pan.
        try:
            self.scene.refresh()
            self._refresh_tree()
            self._refresh_board()
            self._refresh_validation()
            self._refresh_connect_targets()
        except sqlite3.Error as exc:
            logger.error("refresh_all failed: %s", exc, exc_info=True)
            self.statusBar().showMessage(f"Database error while refreshing: {exc}")
            return
        self.minimap.update()
        # Our own writes changed the file too — record the new signature
        # so the external-change watcher does not reload right after them.
        if hasattr(self, "_db_signature"):
            self._db_signature = self._db_file_signature()

    def _refresh_tree(self):
        self.tree.clear()

        def add_branch(parent, data):
            for key in sorted(data):
                val = data[key]
                item = QTreeWidgetItem(parent, [key])
                if isinstance(val, dict) and "__node__" in val:
                    item.setText(0, f"{key}  ({val['__type__']})")
                    # Full name as tooltip — the 280 px dock elides long names.
                    item.setToolTip(0, f"{val['__node__']} ({val['__type__']})")
                    # Node rows take their type colour — the folder tree
                    # reads like the canvas (same palette, same meaning).
                    item.setForeground(0, QBrush(QColor(
                        NODE_COLORS.get(val["__type__"], COLORS["text"]))))
                    # Store the node id — never parse the label back.
                    node = self.db.get_node_by_name(val["__node__"])
                    if node:
                        item.setData(0, Qt.UserRole, node.id)
                elif isinstance(val, dict):
                    add_branch(item, val)

        add_branch(self.tree, self.db.get_folder_structure())
        self.tree.expandAll()

    def _refresh_board(self):
        for status, lst in self.board_lists.items():
            lst.clear()
            for n in self.db.list_nodes():
                if n.status != status:
                    continue
                item = QListWidgetItem(f"[{n.type}] {n.name}\n{n.path}")
                item.setData(Qt.UserRole, n.id)
                # Cards sit on the raised panel surface instead of
                # blending into the column background.
                item.setBackground(QBrush(QColor(COLORS["panel2"])))
                item.setForeground(QBrush(QColor(COLORS["text"])))
                lst.addItem(item)

    def _refresh_validation(self):
        self.validation_list.clear()
        v = self.db.validate()
        total = sum(len(x) for x in v.values())
        if total == 0:
            ok_item = QListWidgetItem("✓ No problems — graph is clean.")
            ok_item.setForeground(QBrush(QColor(COLORS["ok"])))
            self.validation_list.addItem(ok_item)
            return
        for n in v["orphan_nodes"]:
            it = QListWidgetItem(f"Orphan: {n['name']} ({n['type']}) — no connections")
            it.setForeground(QBrush(QColor(COLORS["warn"])))
            self.validation_list.addItem(it)
        for name in v["duplicate_names"]:
            it = QListWidgetItem(f"Duplicate name: {name}")
            it.setForeground(QBrush(QColor(COLORS["warn"])))
            self.validation_list.addItem(it)
        for e in v["broken_edges"]:
            it = QListWidgetItem(f"Broken edge: {e['id']}")
            it.setForeground(QBrush(QColor(COLORS["error"])))
            self.validation_list.addItem(it)
        for n in v["invalid_paths"]:
            it = QListWidgetItem(f"Invalid path: {n['name']} → {n['path']}")
            it.setForeground(QBrush(QColor(COLORS["error"])))
            self.validation_list.addItem(it)

    def _refresh_connect_targets(self):
        cur = self.connect_target.currentData()
        self.connect_target.clear()
        for n in self.db.list_nodes():
            self.connect_target.addItem(f"{n.name} ({n.type})", n.id)
        if cur:
            idx = self.connect_target.findData(cur)
            if idx >= 0:
                self.connect_target.setCurrentIndex(idx)

    # -- node CRUD ------------------------------------------------------------------
    def create_node_from_template(self, node_type):
        with self._db_guard("Create node"):
            path, status = TEMPLATES[node_type]
            base = Path(path).name
            name = base
            i = 2
            while self.db.get_node_by_name(name):
                name = f"{base}{i}"
                i += 1
            # Place the new node at the centre of the visible view, not
            # at (0,0) where every 1-click create used to stack on top
            # of the others.
            centre = self.view.mapToScene(self.view.viewport().rect().center())
            n = len(self.db.list_nodes())
            node = Node(name=name, type=node_type, path=path, status=status,
                        purpose=f"New {node_type} — edit me in the Inspector",
                        x=float(centre.x()) - 110 + (n % 5) * 24,
                        y=float(centre.y()) - 44 + (n % 5) * 24)
            self.db.add_node(node)
            self.refresh_all()
            self.select_node(node.id)
            self.statusBar().showMessage(f"Created {node_type} '{name}' — rename it in the Inspector.")

    def _on_empty_double_click(self, pos):
        with self._db_guard("Create node"):
            node = Node(name="NewNode", type="System",
                        path="Content/Blueprints/System/NewNode", status="Idea",
                        purpose="Double-click created node — edit in Inspector",
                        x=float(pos.x()), y=float(pos.y()))
            self.db.add_node(node)
            self.scene.refresh()
            self._refresh_tree()
            self._refresh_board()
            self.select_node(node.id)

    def _on_node_moved(self, node_id, x, y):
        with self._db_guard("Save node position"):
            node = self.db.get_node(node_id)
            if node:
                # Free dragging: a hand-dragged node becomes manual, so
                # the Mind Map tree layout never snaps it back on the
                # next refresh. Only Auto Layout clears this flag.
                node.x, node.y = float(x), float(y)
                node.pos_manual = True
                self.db.update_node(node)
                # Own write: record the new signature, or the 2 s
                # external-change watcher mistakes our own drag commit
                # for an AI edit and reloads (rebuilding the scene)
                # while the drag is still going — the node jumps back
                # to its last saved position. refresh_all() does this
                # too, but this path does not call it.
                self._db_signature = self._db_file_signature()

    def _on_canvas_selected(self, value):
        if isinstance(value, str) and value.startswith("__connect__:"):
            _, src, dst = value.split(":")
            try:
                self.db.add_edge(Edge(from_id=src, to_id=dst, relation="Uses"))
                self.statusBar().showMessage("Edge created.")
            except (ValueError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "Cannot connect", str(exc))
            self.refresh_all()
            self.select_node(dst)
            return
        self.select_node(value)

    def _on_tree_clicked(self, item, _col):
        # Node id stored in UserRole by _refresh_tree — never parse the label.
        node_id = item.data(0, Qt.UserRole)
        node = self.db.get_node(node_id) if node_id else None
        if node is None:
            # Folder row: fall back to the name before "  (Type)".
            node = self.db.get_node_by_name(item.text(0).split("  (")[0])
        if node:
            self.select_node(node.id, center=True)

    def _on_card_moved(self, node_id, new_status):
        with self._db_guard("Move card"):
            node = self.db.get_node(node_id)
            if node and node.status != new_status:
                node.status = new_status
                self.db.update_node(node)
                self.refresh_all()

    def select_node(self, node_id, center=False):
        self.selected_id = node_id
        node = self.db.get_node(node_id) if node_id else None
        if not node:
            self.inspector_dock.hide()
            return
        self._building_inspector = True
        self.f_name.setText(node.name)
        self.f_path.setText(node.path)
        self.f_type.setCurrentText(node.type)
        self.f_status.setCurrentText(node.status)
        self.f_tags.setText(node.tags)
        self.f_purpose.setPlainText(node.purpose)
        self.f_notes.setPlainText(node.notes)
        self.f_extra.setPlainText(json.dumps(node.extra or {}, indent=2, ensure_ascii=False))
        self._building_inspector = False
        self._refresh_connect_targets()
        self.inspector_dock.show()
        # Highlight on canvas. Only re-centre when the selection came
        # from the tree/search — a canvas click must not yank the view.
        item = self.scene.node_items.get(node_id)
        if item:
            self.scene.clearSelection()
            item.setSelected(True)
            if center:
                self.view.centerOn(item)

    def _schedule_inspector_save(self):
        """M5: debounce inspector QTextEdit autosave (~500 ms)."""
        if self._building_inspector or not self.selected_id:
            return
        self._inspector_timer.start()

    def _save_inspector(self):
        if self._building_inspector or not self.selected_id:
            return
        with self._db_guard("Save inspector"):
            node = self.db.get_node(self.selected_id)
            if not node:
                return
            node.name = self.f_name.text().strip() or node.name
            node.path = self.f_path.text().strip()
            node.type = self.f_type.currentText()
            node.status = self.f_status.currentText()
            node.tags = self.f_tags.text()
            node.purpose = self.f_purpose.toPlainText()
            node.notes = self.f_notes.toPlainText()
            try:
                node.extra = json.loads(self.f_extra.toPlainText() or "{}")
            except ValueError:
                QMessageBox.warning(self, "Extra JSON", "Extra is not valid JSON — kept the old value.")
            self.db.update_node(node)
            # Own write (same reason as _on_node_moved): refresh_all()
            # is not called here, so record the signature or the
            # external-change watcher reloads on our own save.
            self._db_signature = self._db_file_signature()
            # Refresh views without losing the inspector
            self.scene.refresh()
            self._refresh_tree()
            self._refresh_board()
            self._refresh_validation()

    def _delete_selected(self):
        if not self.selected_id:
            return
        node = self.db.get_node(self.selected_id)
        if node and QMessageBox.question(
                self, "Delete", f"Delete node '{node.name}' and its edges?") == QMessageBox.Yes:
            with self._db_guard("Delete node"):
                # H4: auto-backup first, and keep the deleted node+edges in
                # memory so Ctrl+Z (Undo Delete) can restore them.
                self.db.save_snapshot(
                    f"auto-backup before delete {node.name} {now_iso()}")
                edges = [e.to_dict() for e in self.db.list_edges()
                         if e.from_id == node.id or e.to_id == node.id]
                self._last_deleted = (node.to_dict(), edges)
                self.db.delete_node(node.id)
                self.selected_id = None
                self.inspector_dock.hide()
                self.refresh_all()
                self._undo_action.setEnabled(True)
                self.statusBar().showMessage(
                    f"Deleted '{node.name}' (auto-backup snapshot saved). "
                    "Undo Delete (Ctrl+Z) restores it.")

    def _undo_delete(self):
        """H4: restore the last deleted node + its edges from memory."""
        if not self._last_deleted:
            return
        node_dict, edge_dicts = self._last_deleted
        self._last_deleted = None
        self._undo_action.setEnabled(False)
        with self._db_guard("Undo delete"):
            if self.db.get_node(node_dict["id"]) is None:
                self.db.add_node(Node(**{k: v for k, v in node_dict.items()
                                         if k in Node.__dataclass_fields__}))
            for ed in edge_dicts:
                try:
                    if (self.db.get_node(ed["from_id"]) is not None
                            and self.db.get_node(ed["to_id"]) is not None):
                        self.db.add_edge(Edge(**ed))
                except ValueError:
                    pass
            self.refresh_all()
            self.statusBar().showMessage(f"Restored '{node_dict['name']}'.")

    def _connect_from_inspector(self):
        if not self.selected_id:
            return
        target = self.connect_target.currentData()
        if not target or target == self.selected_id:
            return
        try:
            self.db.add_edge(Edge(from_id=self.selected_id, to_id=target,
                                  relation=self.connect_rel.currentText()))
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Cannot connect", str(exc))
            return
        self.refresh_all()
        self.statusBar().showMessage("Edge created.")

    def _search_cycle(self, direction=1):
        """Enter in the search box walks the matches (Shift+Enter back).

        The first Enter for a new query runs the search and lands on
        match 1; every further Enter moves to the next match, wrapping
        around. The match is centred on the canvas and the status bar
        shows "n/total: name (type)".
        """
        q = self.search_box.text().strip()
        if not q:
            self.statusBar().showMessage("Type a name to search.")
            return
        if q.lower() != (self._search_query or "").lower():
            try:
                self._search_hits = [n.id for n in self.db.search(q)]
            except sqlite3.Error as exc:
                logger.error("Search failed: %s", exc)
                self.statusBar().showMessage(f"Search failed: {exc}")
                return
            self._search_query = q
            self._search_index = -1
        if not self._search_hits:
            self.statusBar().showMessage(f"No node matches '{q}'.")
            return
        self._search_index = (self._search_index + direction) % len(self._search_hits)
        node_id = self._search_hits[self._search_index]
        # Only switch views if the Board is showing — never re-fit a
        # graph the user is already looking at.
        if self.stack.currentIndex() == 1:
            self.set_view("graph")
        self.select_node(node_id, center=True)
        node = self.db.get_node(node_id)
        if node:
            self.statusBar().showMessage(
                f"Found {self._search_index + 1}/{len(self._search_hits)}: "
                f"{node.name} ({node.type}) — Enter: next, Shift+Enter: previous")

    # -- file actions ---------------------------------------------------------------
    def _new_project(self):
        if QMessageBox.question(self, "New Project", "Delete all nodes, edges and settings?") != QMessageBox.Yes:
            return
        with self._db_guard("New Project"):
            # H4: auto-backup first, and NEVER delete snapshots — the
            # auto-backup (and all older snapshots) must survive.
            self.db.save_snapshot(f"auto-backup before new project {now_iso()}")
            with self.db.conn:
                self.db.conn.execute("DELETE FROM nodes")
                self.db.conn.execute("DELETE FROM edges")
            self.selected_id = None
            self._last_deleted = None
            self._undo_action.setEnabled(False)
            self.refresh_all()
            self.statusBar().showMessage(
                "New project started — previous work saved as an auto-backup snapshot.")

    def _open_db(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open project DB", "", "SQLite DB (*.db);;All files (*)")
        if not path:
            return
        # H3: validate the new file BEFORE closing the old connection.
        try:
            validate_db_file(path)
        except (FileNotFoundError, ValueError, OSError) as exc:
            QMessageBox.warning(self, "Cannot open database",
                                f"'{path}' is not a valid Unreal Project Brain database:\n{exc}")
            return
        try:
            new_db = ProjectDB(path)
        except (sqlite3.Error, ValueError, FileNotFoundError) as exc:
            logger.error("Open DB failed: %s", exc)
            QMessageBox.critical(self, "Database error", f"Could not open {path}: {exc}")
            return
        self.db.close()
        self.db = new_db
        self.scene.db = self.db
        self.selected_id = None
        self.refresh_all()
        self.statusBar().showMessage(f"Opened {path}")

    def _save_snapshot(self):
        with self._db_guard("Save snapshot"):
            snap_id = self.db.save_snapshot(f"Snapshot {len(self.db.list_snapshots()) + 1}")
            self.statusBar().showMessage(f"Snapshot saved: {snap_id}")

    def _restore_snapshot(self):
        snaps = self.db.list_snapshots()
        if not snaps:
            QMessageBox.information(self, "Snapshots", "No snapshots yet.")
            return
        latest = snaps[0]
        if QMessageBox.question(self, "Restore", f"Restore '{latest['name']}'?") == QMessageBox.Yes:
            try:
                # H1: restore_snapshot validates + auto-backs up inside
                # import_data; a corrupt snapshot leaves the DB unchanged.
                self.db.restore_snapshot(latest["id"])
            except (ValueError, sqlite3.Error) as exc:
                logger.error("Restore snapshot failed: %s", exc)
                QMessageBox.critical(self, "Restore failed", str(exc))
                return
            self.refresh_all()
            self.statusBar().showMessage(
                f"Restored '{latest['name']}' (previous state saved as auto-backup).")

    def _import_unreal(self):
        path, _ = QFileDialog.getOpenFileName(self, "Pick a .uproject file", "", "Unreal project (*.uproject)")
        if not path:
            return
        if self._import_thread is not None and self._import_thread.isRunning():
            QMessageBox.information(self, "Import", "An import is already running.")
            return
        # H6: run the scan in a worker thread so the GUI stays responsive.
        self._import_thread = QThread(self)
        self._import_worker = AutoImportWorker(self.db.db_path, path)
        self._import_worker.moveToThread(self._import_thread)
        self._import_thread.started.connect(self._import_worker.run)
        self._import_worker.progress.connect(self._on_import_progress)
        self._import_worker.finished.connect(self._on_import_finished)
        self._import_worker.error.connect(self._on_import_error)
        self._import_worker.finished.connect(self._import_thread.quit)
        self._import_worker.error.connect(self._import_thread.quit)
        self._import_worker.finished.connect(self._import_worker.deleteLater)
        self._import_worker.error.connect(self._import_worker.deleteLater)
        self._import_thread.finished.connect(self._import_thread.deleteLater)
        self._import_thread.finished.connect(self._clear_import_thread)
        self.statusBar().showMessage("Importing from Unreal project…")
        self._import_thread.start()

    def _clear_import_thread(self):
        self._import_thread = None
        self._import_worker = None

    def _on_import_progress(self, done, total, name):
        if total:
            self.statusBar().showMessage(f"Importing… {done}/{total} — {name}")
        else:
            self.statusBar().showMessage(f"Importing… {done} assets found — {name}")

    def _on_import_finished(self, result):
        self.refresh_all()
        msg = f"Imported {result['created']} assets from {result['content_folder']}"
        if result.get("capped"):
            msg += " (capped at 5000 assets)"
        if result.get("warnings"):
            # M11: malformed .uproject (and other) warnings are shown,
            # not silently swallowed.
            for w in result["warnings"]:
                logger.warning("Auto-import warning: %s", w)
            msg += f" — {result['warnings'][0]}"
        self.statusBar().showMessage(msg)

    def _on_import_error(self, message):
        logger.error("Auto-import error: %s", message)
        QMessageBox.warning(self, "Import failed", message)
        self.statusBar().showMessage(f"Import failed: {message}")

    # -- exports (H5) -----------------------------------------------------------
    def _confirm_overwrite(self, path: str) -> bool:
        if Path(path).exists():
            return QMessageBox.question(
                self, "Overwrite?",
                f"'{path}' already exists. Overwrite it?") == QMessageBox.Yes
        return True

    def _export_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export JSON", "project-brain.json", "JSON (*.json)")
        if not path or not self._confirm_overwrite(path):
            return
        try:
            Path(path).write_text(self.db.export_json(), encoding="utf-8")
        except OSError as exc:
            logger.error("Export JSON failed: %s", exc)
            QMessageBox.critical(self, "Export failed", f"Could not write {path}:\n{exc}")
            return
        self.statusBar().showMessage(f"Exported JSON to {path}")

    def _export_markdown(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Markdown", "project-brain.md", "Markdown (*.md)")
        if not path or not self._confirm_overwrite(path):
            return
        try:
            Path(path).write_text(self.db.export_markdown(), encoding="utf-8")
        except OSError as exc:
            logger.error("Export Markdown failed: %s", exc)
            QMessageBox.critical(self, "Export failed", f"Could not write {path}:\n{exc}")
            return
        self.statusBar().showMessage(f"Exported Markdown to {path}")

    def _export_png(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export PNG", "graph.png", "PNG (*.png)")
        if not path or not self._confirm_overwrite(path):
            return
        pix = self.view.grab()
        try:
            ok = pix.save(path)
        except OSError as exc:
            logger.error("Export PNG failed: %s", exc)
            QMessageBox.critical(self, "Export failed", f"Could not write {path}:\n{exc}")
            return
        if not ok:
            QMessageBox.critical(self, "Export failed",
                                 f"Could not save PNG to {path}. Check the folder is writable.")
            return
        self.statusBar().showMessage(f"Exported PNG to {path}")

    def _seed(self):
        with self._db_guard("Seed MainMenu example"):
            seed_mainmenu(self.db)
            self.refresh_all()
            self.statusBar().showMessage("MainMenu example seeded.")


def main(db_path=None):
    import sys
    app = QApplication(sys.argv)
    apply_theme(app)
    # App icon for the whole application (dialogs, taskbar): same file
    # MainWindow uses, failure-safe if the icon is missing.
    _app_icon = get_app_icon()
    if _app_icon is not None:
        app.setWindowIcon(_app_icon)
    try:
        win = MainWindow(db_path)
    except (sqlite3.Error, ValueError, FileNotFoundError) as exc:
        logger.error("Could not open database: %s", exc)
        QMessageBox.critical(None, "Cannot open database", str(exc))
        return 1
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
