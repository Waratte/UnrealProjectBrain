"""XMind-style navigation tests: keyboard tree navigation, Tab/Enter/
Delete/Esc, pan and zoom gestures, minimap jumps, search cycling,
zoom-to-selection, tree activation.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_navigation.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_navigation.py

Needs PySide6 + system OpenGL libs (libEGL); see tests/test_icon.py.
The seeded MainMenu DB has no Game->Map edge, so the tree tests add
one (MyGame -Owns-> MainMenu), giving the tree
MyGame -> MainMenu -> [BP_MainMenuGameMode, WBP_MainMenu]
(children are sorted by type, then name).
"""
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

import unreal_project_brain.gui as gui_mod
from unreal_project_brain.gui import MainWindow
from unreal_project_brain.models import Edge

WAIT_MS = 450  # resize debounce (150 ms) + layout time


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _window():
    _app()
    tmp = tempfile.mkdtemp()
    w = MainWindow(str(Path(tmp) / "navigation.db"))
    w.show()
    QTest.qWait(WAIT_MS)
    return w


def _tree_window():
    """Window whose DB has a real tree: MyGame -> MainMenu -> the two children."""
    w = _window()
    game = w.db.get_node_by_name("MyGame")
    main_menu = w.db.get_node_by_name("MainMenu")
    w.db.add_edge(Edge(from_id=game.id, to_id=main_menu.id, relation="Owns"))
    w.refresh_all()
    return w, game, main_menu


def _node(w, name):
    return w.db.get_node_by_name(name)


def _press_view(w, key, modifiers=Qt.NoModifier):
    w.view.setFocus()
    QTest.keyClick(w.view, key, modifiers)


@contextmanager
def _confirm_yes():
    """Make every QMessageBox.question answer Yes (delete confirmation)."""
    orig = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *args, **kwargs: QMessageBox.Yes)
    try:
        yield
    finally:
        QMessageBox.question = staticmethod(orig)


def _find_tree_item(w, node_id):
    stack = [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
    while stack:
        item = stack.pop()
        if item.data(0, Qt.UserRole) == node_id:
            return item
        stack.extend(item.child(i) for i in range(item.childCount()))
    return None


# -- arrow-key tree navigation ----------------------------------------------

def test_arrow_right_goes_to_first_child():
    w, game, main_menu = _tree_window()
    try:
        w.select_node(game.id)
        _press_view(w, Qt.Key_Right)
        assert w.selected_id == main_menu.id, w.selected_id
    finally:
        w.close()


def test_arrow_left_goes_to_parent():
    w, game, main_menu = _tree_window()
    try:
        w.select_node(main_menu.id)
        _press_view(w, Qt.Key_Left)
        assert w.selected_id == game.id, w.selected_id
    finally:
        w.close()


def test_arrow_down_up_move_between_siblings():
    w, _game, _main_menu = _tree_window()
    try:
        gamemode = _node(w, "BP_MainMenuGameMode")
        widget = _node(w, "WBP_MainMenu")
        w.select_node(gamemode.id)
        _press_view(w, Qt.Key_Down)
        assert w.selected_id == widget.id, w.selected_id
        _press_view(w, Qt.Key_Up)
        assert w.selected_id == gamemode.id, w.selected_id
    finally:
        w.close()


def test_arrow_right_on_leaf_goes_to_next_sibling():
    w, _game, _main_menu = _tree_window()
    try:
        gamemode = _node(w, "BP_MainMenuGameMode")
        widget = _node(w, "WBP_MainMenu")
        w.select_node(gamemode.id)
        _press_view(w, Qt.Key_Right)  # leaf: no child, so next sibling
        assert w.selected_id == widget.id, w.selected_id
        _press_view(w, Qt.Key_Right)  # last sibling: stays put
        assert w.selected_id == widget.id, w.selected_id
    finally:
        w.close()


def test_arrows_with_no_selection_select_root():
    w, game, _main_menu = _tree_window()
    try:
        w._clear_selection()
        assert w.selected_id is None
        _press_view(w, Qt.Key_Right)
        assert w.selected_id == game.id, w.selected_id
    finally:
        w.close()


def test_arrows_work_in_mindmap_mode_too():
    w, game, main_menu = _tree_window()
    try:
        w.select_node(game.id)
        _press_view(w, Qt.Key_Right)
        assert w.selected_id == main_menu.id
        w.set_view("mindmap")
        _press_view(w, Qt.Key_Left)
        assert w.selected_id == game.id, w.selected_id
    finally:
        w.close()


def test_arrows_do_not_fire_while_typing():
    """Arrow/Delete keys in the search box / Inspector must not move
    the selection or delete the node — navigation is canvas-only."""
    w, _game, main_menu = _tree_window()
    try:
        w.select_node(main_menu.id)
        w.search_box.setFocus()
        QTest.keyClick(w.search_box, Qt.Key_Right)
        QTest.keyClick(w.search_box, Qt.Key_Left)
        assert w.selected_id == main_menu.id
        w.f_name.setFocus()
        QTest.keyClick(w.f_name, Qt.Key_Home)  # cursor to start — Delete at end deletes nothing
        before = w.f_name.text()
        QTest.keyClick(w.f_name, Qt.Key_Delete)
        assert w.db.get_node(main_menu.id) is not None, "Delete in the Inspector removed the node"
        assert w.f_name.text() != before, "Delete key did not edit the text field"
    finally:
        w.close()


# -- Tab / Enter / Delete / Esc ----------------------------------------------

def test_tab_creates_child_and_edits_name():
    w, _game, main_menu = _tree_window()
    try:
        w.select_node(main_menu.id)
        _press_view(w, Qt.Key_Tab)
        child = _node(w, "NewNode")
        assert child is not None, "Tab did not create a child node"
        assert w.selected_id == child.id, w.selected_id
        assert any(e.from_id == main_menu.id and e.to_id == child.id
                   for e in w.db.list_edges()), "child has no edge from its parent"
        assert QApplication.focusWidget() is w.f_name, "Tab did not start title editing"
        assert w.f_name.selectedText() == "NewNode"
    finally:
        w.close()


def test_enter_starts_title_edit():
    w, _game, main_menu = _tree_window()
    try:
        w.select_node(main_menu.id)
        _press_view(w, Qt.Key_Return)
        assert QApplication.focusWidget() is w.f_name, "Enter did not focus the title field"
        assert w.f_name.selectedText() == "MainMenu"
    finally:
        w.close()


def test_delete_key_removes_node_with_confirmation():
    w, _game, _main_menu = _tree_window()
    try:
        widget = _node(w, "WBP_MainMenu")
        w.select_node(widget.id)
        with _confirm_yes():
            _press_view(w, Qt.Key_Delete)
        assert w.db.get_node(widget.id) is None, "Delete key did not remove the node"
        assert w._undo_action.isEnabled(), "Undo Delete was not enabled after Delete"
    finally:
        w.close()


def test_escape_clears_selection():
    w, _game, main_menu = _tree_window()
    try:
        w.select_node(main_menu.id)
        assert not w.inspector_dock.isHidden()
        _press_view(w, Qt.Key_Escape)
        assert w.selected_id is None
        assert w.inspector_dock.isHidden()
    finally:
        w.close()


# -- pan and zoom ------------------------------------------------------------

def _wheel(w, angle_y, modifiers=Qt.NoModifier):
    # PySide6 6.8: the `inverted` argument is positional-only and required.
    event = QWheelEvent(QPointF(300, 300), QPointF(300, 300),
                        QPoint(0, 0), QPoint(0, angle_y),
                        Qt.NoButton, modifiers, Qt.NoScrollPhase, False)
    QApplication.sendEvent(w.view.viewport(), event)


def test_ctrl_wheel_zooms_and_plain_wheel_scrolls():
    w = _window()
    try:
        base = w.view.transform().m11()
        _wheel(w, 120, Qt.ControlModifier)
        assert w.view.transform().m11() > base, "Ctrl+wheel did not zoom in"
        assert not w._fit_mode, "Ctrl+wheel did not leave fit mode"
        _wheel(w, -120, Qt.ControlModifier)
        assert abs(w.view.transform().m11() - base) < 1e-6, "Ctrl+wheel out did not restore the zoom"
        # Plain wheel: zoom must not change (it scrolls instead).
        w._zoom(1.25)
        zoomed = w.view.transform().m11()
        before = w.view.verticalScrollBar().value()
        _wheel(w, -120)
        assert abs(w.view.transform().m11() - zoomed) < 1e-9, "plain wheel changed the zoom"
        assert w.view.verticalScrollBar().value() > before, "plain wheel did not scroll"
    finally:
        w.close()


def test_plus_minus_zero_keys():
    w = _window()
    try:
        base = w.view.transform().m11()
        _press_view(w, Qt.Key_Plus)
        assert w.view.transform().m11() > base, "+ did not zoom in"
        _press_view(w, Qt.Key_Minus)
        _press_view(w, Qt.Key_Minus)
        assert w.view.transform().m11() < base, "- did not zoom out"
        _press_view(w, Qt.Key_0)
        assert w._fit_mode, "0 did not restore fit mode"
        assert abs(w.view.transform().m11() - base) < 1e-6, "0 did not restore the fit zoom"
    finally:
        w.close()


def test_space_drag_pans():
    w = _window()
    try:
        w._zoom(1.25)
        w._zoom(1.25)  # zoom in so the scrollbars have room to move
        before = w.view.horizontalScrollBar().value()
        w.view.setFocus()
        QTest.keyPress(w.view, Qt.Key_Space)
        QTest.mousePress(w.view.viewport(), Qt.LeftButton, pos=QPoint(300, 300))
        # QTest tracks the pressed button, so mouseMove needs no buttons arg.
        QTest.mouseMove(w.view.viewport(), QPoint(350, 300))
        QTest.mouseRelease(w.view.viewport(), Qt.LeftButton, pos=QPoint(350, 300))
        QTest.keyRelease(w.view, Qt.Key_Space)
        after = w.view.horizontalScrollBar().value()
        assert after < before, f"Space+drag did not pan: {before} -> {after}"
    finally:
        w.close()


def test_middle_mouse_drag_pans():
    w = _window()
    try:
        w._zoom(1.25)
        w._zoom(1.25)
        before = w.view.horizontalScrollBar().value()
        QTest.mousePress(w.view.viewport(), Qt.MiddleButton, pos=QPoint(300, 300))
        QTest.mouseMove(w.view.viewport(), QPoint(250, 300))
        QTest.mouseRelease(w.view.viewport(), Qt.MiddleButton, pos=QPoint(250, 300))
        after = w.view.horizontalScrollBar().value()
        assert after > before, f"middle-mouse drag did not pan: {before} -> {after}"
    finally:
        w.close()


def test_zoom_to_selection():
    w, _game, main_menu = _tree_window()
    try:
        base = w.view.transform().m11()
        w.select_node(main_menu.id)
        w._zoom_to_selection()
        after = w.view.transform().m11()
        assert after > base, f"zoom-to-selection did not zoom in: {base} -> {after}"
        assert not w._fit_mode
        centre = w.view.mapToScene(w.view.viewport().rect().center())
        node_centre = QPointF(main_menu.x + 110, main_menu.y + 44)
        assert (centre - node_centre).manhattanLength() < 40, (
            f"selected node is not centred: view centre {centre}, node {node_centre}")
        # The F key does the same thing.
        w._fit_view()
        _press_view(w, Qt.Key_F)
        assert w.view.transform().m11() > base, "F key did not zoom to the selection"
    finally:
        w.close()


# -- minimap + tree + search ---------------------------------------------------

def test_minimap_click_moves_viewport():
    """Clicking the minimap jumps the main view to that area.

    centerOn() clamps near the scene edges, so an edge node (WBP) is
    asserted visible rather than exactly centred; a central node
    (MainMenu, zoomed in so the viewport is smaller than the scene)
    is asserted centred.
    """
    w = _window()
    try:
        w._zoom(1.25)
        w._zoom(1.25)  # viewport smaller than the scene — exact centring possible
        main_menu = _node(w, "MainMenu")
        widget = _node(w, "WBP_MainMenu")
        # Move MainMenu out of view first, so the click must move the view.
        w.view.centerOn(QPointF(widget.x + 110, widget.y + 44))

        def click_node(node):
            scale, ox, oy, _bounds = w.minimap._transform()
            cx, cy = node.x + 110, node.y + 44  # node centre, scene coords
            QTest.mouseClick(w.minimap, Qt.LeftButton,
                             pos=QPoint(int(cx * scale + ox), int(cy * scale + oy)))
            return cx, cy

        cx, cy = click_node(main_menu)
        centre = w.view.mapToScene(w.view.viewport().rect().center())
        assert abs(centre.x() - cx) < 40 and abs(centre.y() - cy) < 40, (
            f"minimap click did not centre on MainMenu: centre {centre}, target ({cx},{cy})")
        cx, cy = click_node(widget)
        visible = w.view.mapToScene(w.view.viewport().rect()).boundingRect()
        assert visible.contains(QPointF(cx, cy)), (
            f"minimap click did not bring WBP into view: visible {visible}")
    finally:
        w.close()


def test_tree_double_click_centres_node():
    w, _game, main_menu = _tree_window()
    try:
        item = _find_tree_item(w, main_menu.id)
        assert item is not None, "MainMenu not found in the Project tree"
        rect = w.tree.visualItemRect(item)
        # Single click (itemClicked) selects + centres; double-click
        # (itemActivated) does the same — both paths must work.
        QTest.mouseClick(w.tree.viewport(), Qt.LeftButton, pos=rect.center())
        assert w.selected_id == main_menu.id, w.selected_id
        w._clear_selection()
        QTest.mouseDClick(w.tree.viewport(), Qt.LeftButton, pos=rect.center())
        assert w.selected_id == main_menu.id, w.selected_id
        centre = w.view.mapToScene(w.view.viewport().rect().center())
        node_centre = QPointF(main_menu.x + 110, main_menu.y + 44)
        assert (centre - node_centre).manhattanLength() < 40, (
            f"tree double-click did not centre the node: {centre} vs {node_centre}")
    finally:
        w.close()


def test_search_enter_cycles_matches_and_esc_returns():
    w = _window()
    try:
        # "MainMenu" matches three nodes, ordered by name:
        # BP_MainMenuGameMode, MainMenu, WBP_MainMenu.
        w.search_box.setFocus()
        QTest.keyClicks(w.search_box, "MainMenu")
        QTest.keyClick(w.search_box, Qt.Key_Return)
        assert w.selected_id == _node(w, "BP_MainMenuGameMode").id, w.selected_id
        QTest.keyClick(w.search_box, Qt.Key_Return)
        assert w.selected_id == _node(w, "MainMenu").id, w.selected_id
        QTest.keyClick(w.search_box, Qt.Key_Return, Qt.ShiftModifier)
        assert w.selected_id == _node(w, "BP_MainMenuGameMode").id, w.selected_id
        QTest.keyClick(w.search_box, Qt.Key_Escape)
        assert w.search_box.text() == "", "Esc did not clear the search box"
        assert QApplication.focusWidget() is w.view, "Esc did not return focus to the canvas"
    finally:
        w.close()


def run():
    test_arrow_right_goes_to_first_child()
    test_arrow_left_goes_to_parent()
    test_arrow_down_up_move_between_siblings()
    test_arrow_right_on_leaf_goes_to_next_sibling()
    test_arrows_with_no_selection_select_root()
    test_arrows_work_in_mindmap_mode_too()
    test_arrows_do_not_fire_while_typing()
    test_tab_creates_child_and_edits_name()
    test_enter_starts_title_edit()
    test_delete_key_removes_node_with_confirmation()
    test_escape_clears_selection()
    test_ctrl_wheel_zooms_and_plain_wheel_scrolls()
    test_plus_minus_zero_keys()
    test_space_drag_pans()
    test_middle_mouse_drag_pans()
    test_zoom_to_selection()
    test_minimap_click_moves_viewport()
    test_tree_double_click_centres_node()
    test_search_enter_cycles_matches_and_esc_returns()
    print("Navigation tests PASSED (arrows parent/child/sibling, Tab child, "
          "Enter edit, Delete, Esc, Ctrl+wheel, +/-/0, Space+drag, "
          "middle-drag, zoom-to-selection, minimap click, tree "
          "double-click, search cycling)")


if __name__ == "__main__":
    run()
