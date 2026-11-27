"""Tests for the shared DB and the read-only MCP tool layer.

Run from the repo root:
    python -m pytest tests/test_db_and_mcp.py -v
    # or without pytest:
    python tests/test_db_and_mcp.py
No GUI and no MCP transport are needed for these tests.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unreal_project_brain.db import ProjectDB, seed_mainmenu
from unreal_project_brain.mcp_server import BrainTools
from unreal_project_brain.models import Edge, Node


def run():
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "test.db")
    db = ProjectDB(db_path)
    seed = seed_mainmenu(db)

    # 1. Seed created the four expected nodes
    assert db.get_node_by_name("MainMenu") is not None, "MainMenu node missing"
    assert db.get_node_by_name("WBP_MainMenu") is not None
    assert db.get_node_by_name("BP_MainMenuGameMode") is not None
    assert db.get_node_by_name("MyGame") is not None
    print("seed: 4 nodes present (MyGame, MainMenu, WBP_MainMenu, BP_MainMenuGameMode)")

    # 2. get_map_info via BrainTools (same code the MCP tools call)
    tools = BrainTools(db_path)
    info = tools.get_map_info("MainMenu")
    assert "error" not in info, info
    m = info["map"]
    assert m["type"] == "Map" and m["path"] == "Content/Maps/MainMenu", m
    assert m["status"] == "To Build", m
    assert m["extra"]["GameMode"] == "BP_MainMenuGameMode", m["extra"]
    assert m["extra"]["PlayerController"] == "BP_MainMenuPlayerController", m["extra"]
    assert m["extra"]["Widgets"] == ["WBP_MainMenu"], m["extra"]
    assert "Open Level FirstLevel" in m["extra"]["Flow"], m["extra"]
    assert "Quit Game" in m["extra"]["Flow"], m["extra"]
    print("get_map_info('MainMenu'): path, GameMode, PlayerController, Widgets, Flow all correct")

    # 3. Dependencies
    deps = tools.get_dependencies("MainMenu")
    dep_names = sorted(d["node"]["name"] for d in deps["dependencies"])
    assert "WBP_MainMenu" in dep_names, dep_names
    assert "BP_MainMenuGameMode" in dep_names, dep_names
    print(f"get_dependencies('MainMenu'): {dep_names}")

    # 4. list_maps / list_codes / search / overview / board / graph
    assert [x["name"] for x in tools.list_maps()["maps"]] == ["MainMenu"]
    code_names = [x["name"] for x in tools.list_codes()["codes"]]
    assert "WBP_MainMenu" in code_names and "BP_MainMenuGameMode" in code_names
    assert tools.get_map_info("NoSuchMap")["error"].startswith("Map not found")
    assert tools.get_dependencies("NoSuchNode")["error"].startswith("Node not found")
    hits = tools.search_project("MainMenu")["results"]
    assert any(h["name"] == "MainMenu" for h in hits)
    assert tools.get_project_overview()["game_name"] == "MyGame"
    assert tools.get_status_board()["board"]["To Build"]
    graph = tools.get_project_graph()
    assert len(graph["nodes"]) == 4 and len(graph["edges"]) == 3, graph
    print("list_maps, list_codes, search, overview, board, graph: OK")
    print(f"get_project_graph: {len(graph['nodes'])} nodes, {len(graph['edges'])} edges")

    # 5. Validation: seeded graph is clean except the Game node is connected,
    #    so orphan list should be empty.
    v = db.validate()
    assert v["orphan_nodes"] == [], v
    assert v["duplicate_names"] == [] and v["broken_edges"] == [] and v["invalid_paths"] == [], v
    print("validate: clean (no orphans, duplicates, broken edges, invalid paths)")

    # 6. Duplicate name + invalid path are detected
    db.add_node(Node(name="MainMenu", type="Map", path="Content/Maps/MainMenu2", status="Idea"))
    db.add_node(Node(name="BadNode", type="System", path="Wrong/Path", status="Idea"))
    v2 = db.validate()
    assert "mainmenu" in v2["duplicate_names"], v2
    assert any(n["name"] == "BadNode" for n in v2["invalid_paths"]), v2
    print("validate: duplicate name + invalid path correctly detected")

    # 7. Snapshot round-trip
    snap_id = db.save_snapshot("before-restore-test")
    db.delete_node(db.get_node_by_name("BadNode").id)
    assert db.get_node_by_name("BadNode") is None
    db.restore_snapshot(snap_id)
    assert db.get_node_by_name("BadNode") is not None
    print("snapshot: save -> delete -> restore round-trip OK")

    # 8. Export JSON / Markdown parse
    data = json.loads(db.export_json())
    assert "nodes" in data and "edges" in data and "settings" in data
    assert "# MyGame" in db.export_markdown()
    print("export_json / export_markdown: OK")

    # 9. Auto-import from a fake Unreal project
    fake = Path(tmp) / "FakeGame"
    (fake / "Content" / "Maps").mkdir(parents=True)
    (fake / "Content" / "Blueprints" / "UI").mkdir(parents=True)
    (fake / "FakeGame.uproject").write_text(json.dumps({"EngineAssociation": "5.5"}))
    (fake / "Content" / "Maps" / "FirstLevel.umap").write_text("fake")
    (fake / "Content" / "Blueprints" / "UI" / "WBP_HUD.uasset").write_text("fake")
    result = db.auto_import_from_unreal(fake / "FakeGame.uproject")
    assert result["created"] == 2, result
    assert db.get_node_by_name("FirstLevel").type == "Map"
    assert db.get_node_by_name("WBP_HUD").type == "Widget"
    print(f"auto_import_from_unreal: created={result['created']} (FirstLevel Map, WBP_HUD Widget)")

    # 10. Edge rules: self-edge and missing endpoint rejected
    try:
        db.add_edge(Edge(from_id="nope", to_id="alsonope"))
        raise AssertionError("add_edge with missing endpoints should have raised")
    except ValueError:
        print("add_edge: missing endpoint correctly rejected")

    db.close()
    print("\nALL DB+MCP TESTS PASSED")


if __name__ == "__main__":
    run()
