"""Offscreen GUI smoke test (needs PySide6 + system OpenGL libs).

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python tests/test_gui_offscreen.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication

from unreal_project_brain.gui import MainWindow


def run():
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "smoke.db")
    app = QApplication(sys.argv)
    w = MainWindow(db_path)
    assert w.windowTitle() == "Unreal Project Brain"
    names = sorted(n.name for n in w.db.list_nodes())
    assert names == ["BP_MainMenuGameMode", "MainMenu", "MyGame", "WBP_MainMenu"], names
    assert len(w.scene.items()) > 0
    assert list(w.board_lists) == ["Idea", "To Build", "In Progress", "Done", "Tested"]
    w.create_node_from_template("Widget")
    assert w.db.get_node_by_name("WBP_New") is not None
    w.select_node(w.db.get_node_by_name("WBP_New").id)
    assert not w.inspector_dock.isHidden()
    w.set_view("mindmap")
    assert len(w.scene.items()) > 0
    w.set_view("board")
    assert w.board_lists["To Build"].count() >= 3
    # Export PNG of the canvas (offscreen grab)
    png = Path(tmp) / "graph.png"
    w.set_view("graph")
    w.view.grab().save(str(png))
    assert png.is_file() and png.stat().st_size > 0, "PNG export failed"
    print(f"GUI offscreen smoke test PASSED (nodes={len(w.db.list_nodes())}, png={png.stat().st_size} bytes)")


if __name__ == "__main__":
    run()
