"""Regression tests for the v2 security fixes (H1-H6, M1-M6, M8-M10, M11, M7).

Run from the repo root:
    python tests/test_security_fixes.py
    # GUI parts need PySide6:
    QT_QPA_PLATFORM=offscreen python tests/test_security_fixes.py
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unreal_project_brain.db import (
    MAX_AUTO_IMPORT_ASSETS, ProjectDB, seed_mainmenu, validate_db_file,
)
from unreal_project_brain.mcp_server import BrainTools
from unreal_project_brain.models import Edge, Node


def _fresh_db(tmp, name="t.db"):
    path = str(Path(tmp) / name)
    db = ProjectDB(path)
    seed_mainmenu(db)
    return db, path


def _graph_signature(db):
    return (sorted(n.id for n in db.list_nodes()),
            sorted((e.id, e.from_id, e.to_id) for e in db.list_edges()),
            db.get_settings())


# ---------------------------------------------------------------- H1 / M10
def test_corrupt_snapshot_restore_leaves_db_unchanged(tmp):
    db, _ = _fresh_db(tmp, "h1.db")
    before = _graph_signature(db)
    snap_id = db.save_snapshot("good snapshot")
    # Variant A: snapshot data is not JSON at all.
    db.conn.execute("UPDATE snapshots SET data=? WHERE id=?", ("{not valid json", snap_id))
    db.conn.commit()
    try:
        db.restore_snapshot(snap_id)
        raise AssertionError("corrupt (non-JSON) snapshot restore should raise")
    except ValueError as exc:
        assert "corrupt" in str(exc).lower(), exc
    assert _graph_signature(db) == before, "DB changed after corrupt restore!"
    # Variant B: valid JSON, but a node is missing its required 'name'.
    bad = {"nodes": [{"id": "x1", "type": "Map", "path": "Content/Maps/X",
                      "status": "Idea"}],
           "edges": [], "settings": {}}
    db.conn.execute("UPDATE snapshots SET data=? WHERE id=?",
                    (json.dumps(bad), snap_id))
    db.conn.commit()
    try:
        db.restore_snapshot(snap_id)
        raise AssertionError("snapshot with nameless node should raise")
    except ValueError:
        pass
    assert _graph_signature(db) == before, "DB changed after invalid-payload restore!"
    # Variant C: valid JSON, edge endpoint does not exist.
    bad2 = {"nodes": [{"id": "x1", "name": "X", "type": "Map",
                       "path": "Content/Maps/X", "status": "Idea"}],
            "edges": [{"id": "e1", "from_id": "x1", "to_id": "ghost",
                       "relation": "Uses"}],
            "settings": {}}
    db.conn.execute("UPDATE snapshots SET data=? WHERE id=?",
                    (json.dumps(bad2), snap_id))
    db.conn.commit()
    try:
        db.restore_snapshot(snap_id)
        raise AssertionError("snapshot with dangling edge should raise")
    except ValueError:
        pass
    assert _graph_signature(db) == before, "DB changed after dangling-edge restore!"
    db.close()
    print("H1: corrupt snapshot restore (non-JSON / missing name / dangling edge) "
          "leaves DB unchanged")


def test_import_missing_edge_key_leaves_db_unchanged(tmp):
    db, _ = _fresh_db(tmp, "h1b.db")
    before = _graph_signature(db)
    payload = db.get_graph()
    # Edge missing its 'to_id' key.
    payload["edges"] = [{"id": "e-bad", "from_id": payload["nodes"][0]["id"],
                         "relation": "Uses"}]
    try:
        db.import_data(payload)
        raise AssertionError("import with missing edge key should raise")
    except ValueError:
        pass
    assert _graph_signature(db) == before
    # Duplicate node ids.
    payload = db.get_graph()
    payload["nodes"].append(dict(payload["nodes"][0]))
    try:
        db.import_data(payload)
        raise AssertionError("import with duplicate node ids should raise")
    except ValueError:
        pass
    assert _graph_signature(db) == before
    # Invalid type / status / relation are rejected, not coerced.
    payload = db.get_graph()
    payload["nodes"][0]["type"] = "NotAType"
    try:
        db.import_data(payload)
        raise AssertionError("import with invalid node type should raise")
    except ValueError:
        pass
    assert _graph_signature(db) == before
    db.close()
    print("H1/M10: import with missing edge key / duplicate ids / invalid type "
          "leaves DB unchanged")


def test_valid_import_still_works_and_backs_up(tmp):
    db, _ = _fresh_db(tmp, "h1c.db")
    snaps_before = len(db.list_snapshots())
    payload = db.get_graph()
    payload["settings"]["game_name"] = "Renamed"
    db.import_data(payload)
    assert db.get_setting("game_name") == "Renamed"
    assert len(db.list_snapshots()) == snaps_before + 1, "import must auto-backup"
    assert db.list_snapshots()[0]["name"].startswith("auto-backup before import")
    db.close()
    print("H1: valid import applies AND saves an auto-backup snapshot")


# ---------------------------------------------------------------- H3
def test_validate_db_file(tmp):
    _, path = _fresh_db(tmp, "h3.db")
    validate_db_file(path)  # valid file: no exception
    garbage = Path(tmp) / "garbage.db"
    garbage.write_bytes(b"this is not a sqlite file at all, just text........")
    try:
        validate_db_file(garbage)
        raise AssertionError("garbage file should fail validation")
    except ValueError:
        pass
    try:
        validate_db_file(str(Path(tmp) / "missing.db"))
        raise AssertionError("missing file should raise FileNotFoundError")
    except FileNotFoundError:
        pass
    try:
        ProjectDB(garbage)
        raise AssertionError("ProjectDB should refuse a garbage file")
    except ValueError:
        pass
    try:
        ProjectDB(str(Path(tmp) / "missing2.db"), allow_create=False)
        raise AssertionError("MCP-style open should refuse to auto-create")
    except FileNotFoundError:
        pass
    print("H3: validate_db_file rejects garbage/missing files; "
          "ProjectDB refuses auto-create when allow_create=False")


# ---------------------------------------------------------------- M2
def test_path_traversal_rejected(tmp):
    db, _ = _fresh_db(tmp, "m2.db")
    before = _graph_signature(db)
    bad_paths = ["../Escape", "../../etc/passwd", "/abs/path", "C:/Win/path",
                 "Content\\Maps\\X", "Content/../Maps/X", "..\\Escape",
                 "Content/Maps/../../Secret"]
    for bad in bad_paths:
        try:
            db.add_node(Node(name="Bad", type="Map", path=bad, status="Idea"))
            raise AssertionError(f"path {bad!r} should have been rejected")
        except ValueError:
            pass
        node = db.get_node_by_name("MainMenu")
        try:
            node.path = bad
            db.update_node(node)
            raise AssertionError(f"update to path {bad!r} should have been rejected")
        except ValueError:
            pass
    assert _graph_signature(db) == before
    # Normalisation still works: doubled slashes collapse.
    n = db.add_node(Node(name="Norm", type="Map", path="Content//Maps//Norm",
                         status="Idea"))
    assert n.path == "Content/Maps/Norm", n.path
    # "" is allowed only for the Game root node.
    try:
        db.add_node(Node(name="NoPath", type="System", path="", status="Idea"))
        raise AssertionError("empty path for a non-Game node should be rejected")
    except ValueError:
        pass
    db.close()
    print("M2: '..', absolute, drive, backslash paths rejected on add+update; "
          "empty path only for Game; 'Content//Maps//X' normalised")


def test_duplicate_name_and_path_handling(tmp):
    db, _ = _fresh_db(tmp, "dup.db")
    # Duplicate names are allowed by the DB but flagged by validate().
    db.add_node(Node(name="MainMenu", type="Map", path="Content/Maps/MainMenu2",
                     status="Idea"))
    assert "mainmenu" in db.validate()["duplicate_names"]
    # Duplicate paths are allowed (no unique constraint) — both rows exist.
    db.add_node(Node(name="SamePathA", type="System",
                     path="Content/Blueprints/System/Shared", status="Idea"))
    db.add_node(Node(name="SamePathB", type="System",
                     path="Content/Blueprints/System/Shared", status="Idea"))
    assert len([n for n in db.list_nodes()
                if n.path == "Content/Blueprints/System/Shared"]) == 2
    db.close()
    print("M2/dup: duplicate name allowed but flagged by validate(); "
          "duplicate path allowed, both rows kept")


# ---------------------------------------------------------------- M4 / M1
def test_like_wildcard_escaping(tmp):
    db, _ = _fresh_db(tmp, "m4.db")
    db.add_node(Node(name="Percent%Node", type="System",
                     path="Content/Blueprints/System/Percent", status="Idea"))
    db.add_node(Node(name="PercentXNode", type="System",
                     path="Content/Blueprints/System/PercentX", status="Idea"))
    db.add_node(Node(name="under_score", type="System",
                     path="Content/Blueprints/System/Under", status="Idea"))
    db.add_node(Node(name="underscore", type="System",
                     path="Content/Blueprints/System/Under2", status="Idea"))
    hits = [n.name for n in db.search("Percent%")]
    assert hits == ["Percent%Node"], hits  # % must not act as a wildcard
    hits = [n.name for n in db.search("under_score")]
    assert hits == ["under_score"], hits  # _ must not act as a wildcard
    db.close()
    print("M4: LIKE wildcards % and _ are escaped (literal match only)")


def test_search_limit(tmp):
    db, path = _fresh_db(tmp, "m1.db")
    for i in range(60):
        db.add_node(Node(name=f"LimitTest{i:02d}", type="System",
                         path=f"Content/Blueprints/System/LimitTest{i:02d}",
                         status="Idea"))
    assert len(db.search("LimitTest")) == 50, "default search limit must be 50"
    assert len(db.search("LimitTest", limit=200)) == 60
    assert len(db.search("LimitTest", limit=500)) == 60, "limit clamps at 200"
    tools = BrainTools(path)
    res = tools.search_project("LimitTest")
    assert res["limit"] == 50 and res["returned"] == 50, res
    res = tools.search_project("LimitTest", limit=500)
    assert res["limit"] == 200 and res["returned"] == 60, res
    graph = tools.get_project_graph(limit=2)
    assert len(graph["nodes"]) == 2 and graph["truncated"] is True, graph
    assert graph["total_nodes"] == 64 and graph["warning"], graph
    graph = tools.get_project_graph()
    assert graph["truncated"] is False and len(graph["nodes"]) == 64
    db.close()
    print("M1: search default limit 50 / max 200 (db + MCP); "
          "get_project_graph(limit=2) truncates with totals + warning")


def test_mcp_missing_db_returns_error_not_crash(tmp):
    tools = BrainTools(str(Path(tmp) / "nope.db"))
    res = tools.get_project_overview()
    assert "error" in res and "not found" in res["error"].lower(), res
    print("M9/M1: BrainTools on a missing DB returns {'error': ...} instead of crashing")


def test_fk_migration_for_old_schema(tmp):
    # Build a pre-v2 DB: edges table with no FOREIGN KEY at all.
    old_path = str(Path(tmp) / "old.db")
    conn = sqlite3.connect(old_path)
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
        CREATE TABLE nodes (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'System', path TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Idea', tags TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '', purpose TEXT NOT NULL DEFAULT '',
            extra TEXT NOT NULL DEFAULT '{}', x REAL NOT NULL DEFAULT 0,
            y REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT '');
        CREATE TABLE edges (id TEXT PRIMARY KEY, from_id TEXT NOT NULL,
            to_id TEXT NOT NULL, relation TEXT NOT NULL DEFAULT 'Uses');
        CREATE TABLE snapshots (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            created_at TEXT NOT NULL, data TEXT NOT NULL);
    """)
    conn.execute("INSERT INTO nodes(id,name,type,path) VALUES ('a','A','System','Content/X')")
    conn.execute("INSERT INTO nodes(id,name,type,path) VALUES ('b','B','System','Content/Y')")
    conn.execute("INSERT INTO edges(id,from_id,to_id,relation) VALUES ('e1','a','b','Uses')")
    conn.commit()
    conn.close()
    db = ProjectDB(old_path)
    sql = db.conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='edges'").fetchone()[0]
    assert "FOREIGN KEY" in sql.upper(), sql
    assert len(db.list_edges()) == 1, "existing edge must survive migration"
    try:
        db.conn.execute(
            "INSERT INTO edges(id,from_id,to_id,relation) VALUES ('bad','nope','alsono','Uses')")
        db.conn.commit()
        raise AssertionError("FK should reject an edge with missing endpoints")
    except sqlite3.IntegrityError:
        db.conn.rollback()
    db.close()
    print("M10: old-schema DB migrates edges to real FOREIGN KEYs; "
          "FK rejects dangling edges at the DB level")


# ---------------------------------------------------------------- H6 / M11
def test_auto_import_guards(tmp):
    from unreal_project_brain import db as dbmod
    db, _ = _fresh_db(tmp, "h6.db")
    proj = Path(tmp) / "FakeGame"
    (proj / "Content" / "Maps").mkdir(parents=True)
    (proj / "Content" / "Blueprints" / "UI").mkdir(parents=True)
    (proj / "FakeGame.uproject").write_text("{ this is not json")
    (proj / "Content" / "Maps" / "Good.umap").write_text("fake")
    # Skipped: hidden/cache/build folders, hidden files, escaping symlinks.
    (proj / "Content" / ".git").mkdir()
    (proj / "Content" / ".git" / "Evil.uasset").write_text("fake")
    (proj / "Content" / "Saved").mkdir()
    (proj / "Content" / "Saved" / "SaveGame.uasset").write_text("fake")
    (proj / "Content" / "Intermediate").mkdir()
    (proj / "Content" / "Intermediate" / "Tmp.uasset").write_text("fake")
    (proj / "Content" / "Maps" / ".hidden.uasset").write_text("fake")
    outside = Path(tmp) / "outside"
    outside.mkdir()
    (outside / "Escape.uasset").write_text("fake")
    os.symlink(str(outside / "Escape.uasset"),
               str(proj / "Content" / "Maps" / "Escape.uasset"))
    result = db.auto_import_from_unreal(proj / "FakeGame.uproject")
    assert result["created"] == 1, result  # only Good.umap
    assert db.get_node_by_name("Good") is not None
    for bad in ("Evil", "SaveGame", "Tmp", "Escape"):
        assert db.get_node_by_name(bad) is None, f"{bad} should have been skipped"
    assert result["warnings"], "malformed .uproject must produce a warning (M11)"
    assert any("malformed" in w.lower() for w in result["warnings"]), result["warnings"]
    # Cap: monkeypatch the cap small, create many assets, expect a stop + warning.
    for i in range(5):
        (proj / "Content" / "Maps" / f"Cap{i}.umap").write_text("fake")
    old_cap = dbmod.MAX_AUTO_IMPORT_ASSETS
    try:
        dbmod.MAX_AUTO_IMPORT_ASSETS = 2
        result = db.auto_import_from_unreal(proj / "FakeGame.uproject")
    finally:
        dbmod.MAX_AUTO_IMPORT_ASSETS = old_cap
    assert result["capped"] is True and result["created"] <= 2, result
    assert any("capped" in w.lower() for w in result["warnings"]), result["warnings"]
    db.close()
    print("H6/M11: auto-import skips .git/Saved/Intermediate/hidden/escaping-symlink, "
          "warns on malformed .uproject, caps with a warning")


# ---------------------------------------------------------------- MCP server flags
def _wait_port(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def test_mcp_cli_guards(tmp):
    from unreal_project_brain.mcp_server import main as mcp_main
    _, path = _fresh_db(tmp, "cli.db")
    cwd = os.getcwd()
    os.chdir(tmp)
    try:
        for argv in (
            ["--db", str(Path(tmp) / "missing.db"), "--transport", "stdio"],
            ["--db", path, "--transport", "http", "--host", "0.0.0.0", "--port", "18765"],
            ["--db", path, "--transport", "http", "--host", "0.0.0.0",
             "--port", "18765", "--allow-remote"],
        ):
            try:
                mcp_main(argv)
                raise AssertionError(f"main({argv}) should exit with an error")
            except SystemExit as exc:
                assert exc.code == 2, (argv, exc.code)
    finally:
        os.chdir(cwd)
    print("M1/H3: MCP refuses missing DB, non-loopback bind without "
          "--allow-remote, and remote bind without UPB_MCP_TOKEN")


def test_mcp_bearer_token_live(tmp):
    _, path = _fresh_db(tmp, "tok.db")
    root = Path(__file__).resolve().parents[1]
    port = 18766
    env = {**os.environ, "PYTHONPATH": str(root), "UPB_MCP_TOKEN": "secret123"}
    cmd = [sys.executable, str(root / "mcp_server.py"), "--db", path,
           "--transport", "http", "--port", str(port)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, env=env)
    try:
        assert _wait_port(port), "token server did not start"
        url = f"http://127.0.0.1:{port}/mcp"
        for headers, label in (({}, "no token"),
                               ({"Authorization": "Bearer wrong"}, "wrong token")):
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                urllib.request.urlopen(req, timeout=5)
                raise AssertionError(f"{label}: expected 401")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401, (label, exc.code)
        req = urllib.request.Request(
            url, headers={"Authorization": "Bearer secret123"}, method="GET")
        try:
            urllib.request.urlopen(req, timeout=5)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
        assert code != 401, f"valid token should not get 401 (got {code})"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    print("M1: live HTTP server with UPB_MCP_TOKEN rejects no/wrong token (401) "
          "and lets the correct token through")


# ---------------------------------------------------------------- GUI tests
def _make_window(tmp, name="gui.db"):
    from PySide6.QtWidgets import QApplication
    from unreal_project_brain.gui import MainWindow
    app = QApplication.instance() or QApplication(sys.argv)
    w = MainWindow(str(Path(tmp) / name))
    w.show()
    return app, w


def test_drag_debounce_single_commit_on_release(tmp):
    app, w = _make_window(tmp, "drag.db")
    scene = w.scene
    node = w.db.get_node_by_name("MainMenu")
    item = scene.node_items[node.id]
    writes = {"n": 0}
    orig_update = w.db.update_node

    def counting(n):
        writes["n"] += 1
        return orig_update(n)

    w.db.update_node = counting
    start_x, start_y = node.x, node.y
    for dx in (10, 30, 60, 100, 150):  # five pixel moves, like a drag
        item.setPos(start_x + dx, start_y + dx)
        app.processEvents()
    assert writes["n"] == 0, f"DB was written {writes['n']}x during the drag"
    assert w.db.get_node(node.id).x == start_x, "DB position changed mid-drag"
    scene.commit_pending_moves()  # = mouse-release
    assert writes["n"] == 1, f"release should commit exactly once, got {writes['n']}"
    assert w.db.get_node(node.id).x == start_x + 150
    item.setPos(start_x + 200, start_y + 200)
    scene.commit_pending_moves()
    assert writes["n"] == 2, "second drag should add exactly one more commit"
    w.db.update_node = orig_update
    w.close()
    print("M6: 5 pixel moves write 0x to the DB; mouse-release commits exactly 1x")


def test_board_drop_moves_dragged_card(tmp):
    from PySide6.QtCore import QMimeData, QPoint, Qt
    from PySide6.QtGui import QDropEvent
    from unreal_project_brain.gui import BoardList
    app, w = _make_window(tmp, "board.db")
    w.set_view("board")
    src = w.board_lists["To Build"]
    dst = w.board_lists["Done"]  # empty column
    assert dst.count() == 0
    item = src.item(0)
    node_id = item.data(Qt.UserRole)
    # Simulate what startDrag records (the dragged card's id).
    src._dragged_id = node_id
    BoardList._last_drag_source = src
    mime = QMimeData()  # keep a reference: QDropEvent does not own it
    ev = QDropEvent(QPoint(5, 5), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
    dst.dropEvent(ev)
    app.processEvents()
    assert w.db.get_node(node_id).status == "Done", "drop on empty column must move the card"
    assert dst.count() == 1 and src.count() == 2
    w.close()
    print("M8: dropping a card on the empty Done column moves the dragged card")


def test_export_unwritable_path_handled(tmp):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    app, w = _make_window(tmp, "exp.db")
    # JSON export to an unwritable path: must show an error box, not crash.
    with mock.patch.object(QFileDialog, "getSaveFileName",
                           return_value=("/proc/does-not-exist/x.json", "")), \
         mock.patch.object(QMessageBox, "critical") as critical:
        w._export_json()
    assert critical.call_count == 1, "export failure must show a critical message box"
    # PNG export to an unwritable path: pix.save() fails -> error box, not crash.
    with mock.patch.object(QFileDialog, "getSaveFileName",
                           return_value=("/proc/does-not-exist/x.png", "")), \
         mock.patch.object(QMessageBox, "critical") as critical:
        w._export_png()
    assert critical.call_count == 1, "PNG save failure must show a critical message box"
    # Overwrite: user says No -> file untouched, no write attempted.
    target = Path(tmp) / "keep.json"
    target.write_text("ORIGINAL", encoding="utf-8")
    with mock.patch.object(QFileDialog, "getSaveFileName",
                           return_value=(str(target), "")), \
         mock.patch.object(QMessageBox, "question",
                           return_value=QMessageBox.No), \
         mock.patch.object(QMessageBox, "critical") as critical:
        w._export_json()
    assert target.read_text(encoding="utf-8") == "ORIGINAL"
    assert critical.call_count == 0
    w.close()
    print("H5: export to unwritable path shows an error box (no crash); "
          "declined overwrite leaves the file untouched")


def test_delete_undo_and_new_project_keep_snapshots(tmp):
    from PySide6.QtWidgets import QMessageBox
    app, w = _make_window(tmp, "undo.db")
    w.db.save_snapshot("keep me")
    node = w.db.get_node_by_name("MainMenu")
    edges_before = len(w.db.list_edges())
    w.select_node(node.id)
    with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
        w._delete_selected()
    assert w.db.get_node_by_name("MainMenu") is None
    assert any(s["name"].startswith("auto-backup before delete")
               for s in w.db.list_snapshots()), "delete must auto-backup"
    w._undo_delete()
    assert w.db.get_node_by_name("MainMenu") is not None
    assert w.db.get_node(node.id).id == node.id, "undo must restore the same node id"
    assert len(w.db.list_edges()) == edges_before, "undo must restore the edges"
    with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
        w._new_project()
    assert w.db.list_nodes() == [], "New Project must clear nodes"
    names = [s["name"] for s in w.db.list_snapshots()]
    assert "keep me" in names, "New Project must NOT delete snapshots"
    assert any(n.startswith("auto-backup before new project") for n in names)
    w.close()
    print("H4: delete auto-backs up + Ctrl+Z restores node and edges; "
          "New Project keeps snapshots incl. its auto-backup")


def test_open_db_refuses_invalid_file(tmp):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    app, w = _make_window(tmp, "open.db")
    garbage = Path(tmp) / "garbage.db"
    garbage.write_bytes(b"not a sqlite file, just text....................")
    with mock.patch.object(QFileDialog, "getOpenFileName",
                           return_value=(str(garbage), "")), \
         mock.patch.object(QMessageBox, "warning") as warned:
        w._open_db()
    assert warned.call_count == 1, "invalid file must warn the user"
    assert w.db.get_node_by_name("MainMenu") is not None, "old DB must stay open"
    w.close()
    print("H3: _open_db refuses an invalid file and keeps the old DB open")


def test_inspector_autosave_debounce(tmp):
    from PySide6.QtCore import QEventLoop, QTimer
    app, w = _make_window(tmp, "insp.db")
    node = w.db.get_node_by_name("MainMenu")
    w.select_node(node.id)
    w.f_purpose.setPlainText("autosaved purpose text")
    loop = QEventLoop()
    QTimer.singleShot(1200, loop.quit)  # debounce is 500 ms
    loop.exec()
    assert w.db.get_node(node.id).purpose == "autosaved purpose text", \
        "purpose QTextEdit must autosave without pressing Save"
    w.close()
    print("M5: inspector purpose autosaves ~500 ms after typing stops")


def test_auto_import_worker_thread(tmp):
    from PySide6.QtCore import QEventLoop, QThread, QTimer
    from unreal_project_brain.gui import AutoImportWorker
    app, w = _make_window(tmp, "worker.db")
    db_path = w.db.db_path
    w.close()
    proj = Path(tmp) / "WGame"
    (proj / "Content" / "Maps").mkdir(parents=True)
    (proj / "WGame.uproject").write_text(json.dumps({"EngineAssociation": "5.5"}))
    (proj / "Content" / "Maps" / "First.umap").write_text("fake")
    (proj / "Content" / "Maps" / "Second.umap").write_text("fake")
    worker = AutoImportWorker(db_path, str(proj / "WGame.uproject"))
    thread = QThread()
    worker.moveToThread(thread)
    result, progress = {}, {"n": 0}
    loop = QEventLoop()
    worker.finished.connect(lambda r: (result.update(r), loop.quit()))
    worker.error.connect(lambda e: (result.update({"error": e}), loop.quit()))
    worker.progress.connect(lambda d, t, n: progress.__setitem__("n", progress["n"] + 1))
    thread.started.connect(worker.run)
    thread.start()
    QTimer.singleShot(15000, loop.quit)  # timeout guard
    loop.exec()
    thread.quit()
    thread.wait(5000)
    assert "error" not in result, result
    assert result.get("created") == 2, result
    assert progress["n"] >= 1, "worker must emit progress"
    check = ProjectDB(db_path)
    assert check.get_node_by_name("First") is not None
    assert check.get_node_by_name("Second") is not None
    check.close()
    print("H6: AutoImportWorker runs in a QThread (GUI thread stays in its "
          "event loop), emits progress, creates both nodes")


def run():
    tmp = tempfile.mkdtemp()
    test_corrupt_snapshot_restore_leaves_db_unchanged(tmp)
    test_import_missing_edge_key_leaves_db_unchanged(tmp)
    test_valid_import_still_works_and_backs_up(tmp)
    test_validate_db_file(tmp)
    test_path_traversal_rejected(tmp)
    test_duplicate_name_and_path_handling(tmp)
    test_like_wildcard_escaping(tmp)
    test_search_limit(tmp)
    test_mcp_missing_db_returns_error_not_crash(tmp)
    test_fk_migration_for_old_schema(tmp)
    test_auto_import_guards(tmp)
    test_mcp_cli_guards(tmp)
    test_mcp_bearer_token_live(tmp)
    test_drag_debounce_single_commit_on_release(tmp)
    test_board_drop_moves_dragged_card(tmp)
    test_export_unwritable_path_handled(tmp)
    test_delete_undo_and_new_project_keep_snapshots(tmp)
    test_open_db_refuses_invalid_file(tmp)
    test_inspector_autosave_debounce(tmp)
    test_auto_import_worker_thread(tmp)
    print("\nALL SECURITY-FIX TESTS PASSED")


if __name__ == "__main__":
    run()
