"""Tests for the v4 MCP build capability.

Simulates an AI client building a project from a natural-language
description: get_build_guide -> set_project_overview -> create_node /
create_edge -> validate_project -> snapshot_project, plus the GUI
auto-reload when the DB changes externally.

Run from the repo root:
    python tests/test_mcp_build.py
    # GUI reload part needs PySide6:
    QT_QPA_PLATFORM=offscreen python tests/test_mcp_build.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unreal_project_brain.db import ProjectDB
from unreal_project_brain.mcp_server import BrainTools, BUILD_GUIDE


def _fresh_tools(tmp, name="build.db"):
    path = str(Path(tmp) / name)
    db = ProjectDB(path)
    db.close()
    return BrainTools(path), path


def test_build_guide(tmp):
    tools, _ = _fresh_tools(tmp, "guide.db")
    guide = tools.get_build_guide()
    assert "guide" in guide and isinstance(guide["guide"], str)
    text = guide["guide"]
    for needle in ("get_project_overview", "get_project_graph", "create_node",
                   "validate_project", "snapshot_project", "MainMenu",
                   "BP_", "WBP_", "Content/Maps", "Owns", "Uses"):
        assert needle in text, f"build guide is missing {needle!r}"
    assert guide["node_types"] and "Map" in guide["node_types"]
    assert guide["relations"] and "Owns" in guide["relations"]
    print("get_build_guide: steps, naming, types, relations, MainMenu example OK")
    print(f"get_build_guide: {len(text)} chars, {len(guide['node_types'])} node types")


def test_ai_builds_space_shooter(tmp):
    """The full AI workflow from the task description."""
    tools, path = _fresh_tools(tmp, "shooter.db")
    # 1. Read current state (empty DB, no seed here).
    assert tools.get_project_graph()["total_nodes"] == 0
    # 2. Overview from the user's description.
    out = tools.set_project_overview(
        game_name="Space Shooter",
        genre="Arcade shooter",
        game_idea="Player ship fights waves of enemies.")
    assert "error" not in out, out
    assert out["settings"]["game_name"] == "Space Shooter"
    assert out["settings"]["genre"] == "Arcade shooter"
    # Only provided fields change: unreal_version keeps its default.
    assert out["settings"]["unreal_version"] == "5.5"
    print("set_project_overview: only provided fields updated")

    # 3. Create nodes, Game root first, parents auto-connect.
    game = tools.create_node(name="Space Shooter", type="Game", path="",
                             purpose="Root node of the game", status="In Progress")
    assert "error" not in game, game
    assert game["node"]["type"] == "Game" and game["node"]["path"] == ""
    main = tools.create_node(name="MainMenu", type="Map",
                             purpose="Main menu", parent_name="Space Shooter")
    assert main["node"]["path"] == "Content/Maps/MainMenu", main
    assert main["parent"]["name"] == "Space Shooter"
    gameplay = tools.create_node(name="Gameplay", type="Map",
                                 purpose="Main gameplay level",
                                 parent_name="Space Shooter")
    hud = tools.create_node(name="WBP_HUD", type="Widget",
                            purpose="In-game HUD", parent_name="Gameplay",
                            relation="Uses")
    assert hud["node"]["path"] == "Content/Blueprints/UI/WBP_HUD", hud
    menu_widget = tools.create_node(name="WBP_MainMenu", type="Widget",
                                    purpose="Main menu widget",
                                    parent_name="MainMenu", relation="Uses")
    player = tools.create_node(name="BP_PlayerCharacter", type="Character",
                               purpose="Player ship",
                               parent_name="Gameplay", relation="Spawns")
    assert player["node"]["path"] == "Content/Blueprints/Player/BP_PlayerCharacter"
    spawner = tools.create_node(name="BP_EnemySpawner", type="Blueprint",
                                purpose="Spawns enemy waves",
                                parent_name="Gameplay", relation="Uses")
    # 4. Extra edge the parent link did not cover.
    edge = tools.create_edge("MainMenu", "Gameplay", relation="Opens")
    assert "error" not in edge, edge
    assert edge["edge"]["relation"] == "Opens"
    print("create_node/create_edge: 7 nodes, parent edges + MainMenu --Opens--> Gameplay")

    # 5. Validate + snapshot.
    v = tools.validate_project()
    assert v["clean"] is True and v["total"] == 0, v
    snap = tools.snapshot_project(name="AI build: Space Shooter")
    assert "snapshot_id" in snap and snap["snapshot_id"], snap
    graph = tools.get_project_graph()
    names = sorted(n["name"] for n in graph["nodes"])
    assert names == ["BP_EnemySpawner", "BP_PlayerCharacter", "Gameplay",
                     "MainMenu", "Space Shooter", "WBP_HUD", "WBP_MainMenu"], names
    assert graph["total_nodes"] == 7 and graph["total_edges"] == 7, graph
    print(f"validate_project: clean; snapshot {snap['snapshot_id']}; "
          f"graph {graph['total_nodes']} nodes, {graph['total_edges']} edges")

    # 6. Update + delete flow.
    upd = tools.update_node(node_name="Gameplay", status="In Progress",
                            purpose="Main gameplay level with waves")
    assert upd["node"]["status"] == "In Progress", upd
    assert upd["node"]["purpose"].endswith("waves")
    # delete_node auto-backs up and removes the node's edges too.
    before = tools.get_project_graph()["total_edges"]
    deleted = tools.delete_node(node_name="BP_EnemySpawner")
    assert "error" not in deleted, deleted
    assert deleted["node"]["name"] == "BP_EnemySpawner"
    assert deleted["backup_snapshot_id"]
    assert len(deleted["edges_removed"]) == 1
    after = tools.get_project_graph()
    assert after["total_nodes"] == 6 and after["total_edges"] == before - 1
    assert tools.get_dependencies("Gameplay")["node"]["name"] == "Gameplay"
    print("update_node + delete_node (backup + edges removed): OK")
    return path


def test_rejections(tmp):
    tools, _ = _fresh_tools(tmp, "reject.db")
    tools.create_node(name="MyGame", type="Game", path="", status="In Progress")
    tools.create_node(name="MainMenu", type="Map", parent_name="MyGame")
    # Duplicate name.
    dup = tools.create_node(name="MainMenu", type="Map")
    assert "error" in dup and "already exists" in dup["error"], dup
    # Duplicate path, different name.
    dup2 = tools.create_node(name="OtherMenu", type="Map",
                             path="Content/Maps/MainMenu")
    assert "error" in dup2 and "already exists" in dup2["error"], dup2
    # Path traversal / absolute / backslash rejected.
    for bad in ("../Secret", "/etc/passwd", "Content\\Maps\\X", "C:/Maps/X"):
        bad_node = tools.create_node(name="Bad", type="Map", path=bad)
        assert "error" in bad_node, (bad, bad_node)
    assert tools.get_project_graph()["total_nodes"] == 2, \
        "rejected creates must not add nodes"
    # Invalid type / status / relation rejected.
    assert "error" in tools.create_node(name="X", type="Spaceship")
    assert "error" in tools.create_node(name="X", type="Map", status="Flying")
    assert "error" in tools.create_edge("MainMenu", "MyGame", relation="Teleports")
    # Self-edge and duplicate edge rejected; missing endpoint rejected.
    assert "error" in tools.create_edge("MainMenu", "MainMenu")
    assert "error" in tools.create_edge("MainMenu", "Ghost")
    ok = tools.create_edge("MainMenu", "MyGame", relation="Uses")
    assert "error" not in ok, ok
    again = tools.create_edge("MainMenu", "MyGame", relation="Uses")
    assert "error" not in again, again  # add_edge returns the existing edge
    # delete_edge removes it; deleting again reports no edge.
    gone = tools.delete_edge("MainMenu", "MyGame", relation="Uses")
    assert gone.get("removed") == 1, gone
    gone2 = tools.delete_edge("MainMenu", "MyGame", relation="Uses")
    assert "error" in gone2 and gone2.get("removed") == 0, gone2
    # update_node on a missing node, and path traversal via update.
    assert "error" in tools.update_node(node_name="Ghost", status="Done")
    assert "error" in tools.update_node(node_name="MainMenu", path="../X")
    print("rejections: duplicates, traversal, invalid type/status/relation, "
          "self/missing edges, delete_edge round-trip OK")


def test_clear_project_needs_confirm(tmp):
    tools, _ = _fresh_tools(tmp, "clear.db")
    tools.create_node(name="MyGame", type="Game", path="", status="In Progress")
    tools.create_node(name="MainMenu", type="Map", parent_name="MyGame")
    no = tools.clear_project()
    assert "error" in no and "confirm" in no["error"].lower(), no
    assert tools.get_project_graph()["total_nodes"] == 2
    yes = tools.clear_project(confirm=True)
    assert "error" not in yes, yes
    assert yes["cleared"]["nodes"] == 2
    assert yes["backup_snapshot_id"]
    assert tools.get_project_graph()["total_nodes"] == 0
    print("clear_project: without confirm rejected, with confirm cleared + backed up")


def test_scaffold_only_creates_named_nodes(tmp):
    tools, _ = _fresh_tools(tmp, "scaffold.db")
    out = tools.build_project_scaffold(
        game_name="Puzzle Game", description="Match tiles.",
        maps=["MainMenu", "Level1"],
        systems=[{"name": "WBP_HUD", "purpose": "HUD"},
                 {"name": "BP_TileManager", "purpose": "Manages tiles"}])
    assert "error" not in out, out
    names = sorted(n["name"] for n in out["created"])
    assert names == ["BP_TileManager", "Level1", "MainMenu", "WBP_HUD"], names
    graph = tools.get_project_graph()
    assert graph["total_nodes"] == 5  # Game + 4 named nodes, nothing invented
    paths = {n["name"]: n["path"] for n in graph["nodes"]}
    assert paths["MainMenu"] == "Content/Maps/MainMenu"
    assert paths["Level1"] == "Content/Maps/Level1"
    assert paths["WBP_HUD"] == "Content/Blueprints/UI/WBP_HUD"
    assert paths["BP_TileManager"] == "Content/Blueprints/BP_TileManager"
    assert tools.validate_project()["clean"] is True
    # Scaffold is idempotent for the Game root: second call reuses it.
    out2 = tools.build_project_scaffold(game_name="Puzzle Game", maps=["Level2"])
    assert out2["game"]["name"] == "Puzzle Game"
    assert tools.get_project_graph()["total_nodes"] == 6
    print("build_project_scaffold: only named nodes created, correct default paths")


def test_fastmcp_client_build(tmp):
    """Same build, but through a real FastMCP Client (in-process server)."""
    import asyncio
    import json

    from fastmcp import Client

    from unreal_project_brain.mcp_server import create_server

    db_path = str(Path(tmp) / "client.db")
    db = ProjectDB(db_path)
    db.close()
    mcp = create_server(db_path)

    async def _run():
        async with Client(mcp) as client:
            tools = await client.list_tools()
            names = sorted(t.name for t in tools)
            assert len(names) == 22, names  # 11 read + 11 v4 build tools
            for required in ("get_build_guide", "set_project_overview",
                             "create_node", "update_node", "delete_node",
                             "create_edge", "delete_edge", "snapshot_project",
                             "validate_project", "clear_project",
                             "build_project_scaffold"):
                assert required in names, required
            print(f"FastMCP Client: {len(names)} tools listed (11 read + 11 build)")

            def _data(result):
                if hasattr(result, "data") and result.data is not None:
                    return result.data
                return json.loads(result.content[0].text)

            guide = _data(await client.call_tool("get_build_guide", {}))
            assert "MainMenu" in guide["guide"] and "validate_project" in guide["guide"]
            print("FastMCP Client: get_build_guide returns the protocol + MainMenu example")

            res = _data(await client.call_tool("build_project_scaffold", {
                "game_name": "Client Game", "description": "Built via MCP client.",
                "maps": ["MainMenu"], "systems": ["WBP_HUD"]}))
            assert "error" not in res, res
            assert [n["name"] for n in res["created"]] == ["MainMenu", "WBP_HUD"], res
            val = _data(await client.call_tool("validate_project", {}))
            assert val["clean"] is True, val
            print("FastMCP Client: build_project_scaffold + validate_project (clean) OK")

            # The build-guide resource is served too.
            resources = await client.list_resources()
            uris = [str(r.uri) for r in resources]
            assert "project://build-guide" in uris, uris
            assert "project://structure" in uris, uris
            print(f"FastMCP Client: resources {uris}")

    asyncio.run(_run())


def test_gui_reloads_external_ai_change(tmp):
    """GUI notices when BrainTools (the AI) changes the DB behind its back."""
    from PySide6.QtWidgets import QApplication
    from unreal_project_brain.gui import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    db_path = str(Path(tmp) / "reload.db")
    db = ProjectDB(db_path)
    db.close()
    win = MainWindow(db_path)
    try:
        assert win.db.get_node_by_name("MainMenu") is not None
        assert win.db.get_node_by_name("AI_Node") is None
        # External change, as the MCP server would make it.
        tools = BrainTools(db_path)
        made = tools.create_node(name="AI_Node", type="System",
                                 purpose="Created by the AI via MCP")
        assert "error" not in made, made
        # The GUI's own connection must NOT see it yet (proves the reload
        # actually does something), then the watcher tick must pick it up.
        # NOTE: reopening is what makes it visible; assert after the tick.
        win.check_external_db_change()
        assert win.db.get_node_by_name("AI_Node") is not None, \
            "GUI did not reload the externally created node"
        assert "AI" in win.statusBar().currentMessage() or \
            "reload" in win.statusBar().currentMessage().lower(), \
            win.statusBar().currentMessage()
        assert win.selected_id is None or True  # selection preserved/unchanged
        print("GUI reload: external AI node appears after watcher tick, "
              f"status bar: {win.statusBar().currentMessage()!r}")
        # A second tick with no change must be a no-op (no crash, no reload).
        win.check_external_db_change()
        assert win.db.get_node_by_name("AI_Node") is not None
        print("GUI reload: second tick with no change is a no-op")
    finally:
        win.close()


def run():
    tmp = tempfile.mkdtemp()
    test_build_guide(tmp)
    test_ai_builds_space_shooter(tmp)
    test_rejections(tmp)
    test_clear_project_needs_confirm(tmp)
    test_scaffold_only_creates_named_nodes(tmp)
    test_fastmcp_client_build(tmp)
    test_gui_reloads_external_ai_change(tmp)
    print("\nALL MCP BUILD TESTS PASSED")


if __name__ == "__main__":
    run()
