# Unreal Project Brain

Two separate Python programs, one shared local SQLite database.
No AI inside either program. No direct connection to Unreal from either program.

- **Part 1 — GUI app** (`main_gui.py`): a dark, visual desktop app you open and edit.
  Mind Map / Node Graph / Board views of the same data, not plain text forms.
  Drag from a node's purple port (right edge) onto another node to connect
  them; a minimap in the bottom-right of the canvas shows the whole graph
  and click-to-centre pans the main view.
- **Part 2 — MCP server** (`mcp_server.py`): a separate, read-only MCP server.
  It only serves the project knowledge stored by the GUI. Transports:
  stdio (default, for Claude Code), HTTP (Streamable HTTP, `/mcp`) and
  SSE (`/sse`) — all three were tested live, see Tests below.

An external client such as **Claude Code** connects to **both** MCP servers at once:
this Project Brain server (for project context) and the Unreal MCP server
(for building inside Unreal Editor).

```
GUI app  ──►  UnrealProjectBrain.db  ◄──  MCP server (stdio)
                                            ▲
Claude Code ──► project-brain MCP ──────────┘
Claude Code ──► unreal MCP ──► Unreal Editor
```

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt

# 1. GUI (creates UnrealProjectBrain.db in the current folder and seeds MainMenu)
python main_gui.py

# 2. MCP server, in a separate terminal (stdio is the default for Claude Code)
python mcp_server.py --db UnrealProjectBrain.db --transport stdio

#    or HTTP (Streamable HTTP, endpoint /mcp — tested live):
python mcp_server.py --db UnrealProjectBrain.db --transport http --port 8765
#    or SSE (endpoint /sse — tested live):
python mcp_server.py --db UnrealProjectBrain.db --transport sse --port 8766
#    A client connects to http://127.0.0.1:8765/mcp or http://127.0.0.1:8766/sse
#
#    The MCP server never auto-creates the DB: if the --db file is missing
#    or corrupt it exits with a clear error, unless you pass --allow-create.
#    HTTP/SSE bind to 127.0.0.1 only. To bind elsewhere you must pass BOTH
#    --host <address> AND --allow-remote, and set a bearer token:
#        UPB_MCP_TOKEN=secret123 python mcp_server.py --db UnrealProjectBrain.db \
#            --transport http --host 0.0.0.0 --port 8765 --allow-remote
#    With UPB_MCP_TOKEN set, HTTP/SSE requests without
#    `Authorization: Bearer <token>` are rejected with 401.
```

## Security fixes in v2

See `tests/test_security_fixes.py` — every fix below has a regression test.

**High**
- **H1 — Atomic restore/import:** `import_data` validates the whole payload
  (nodes/edges/settings, required keys, types, duplicate ids, edge
  endpoints exist) *before* deleting anything, applies it in ONE
  transaction with rollback on error, and auto-saves a backup snapshot
  (`auto-backup before restore/import <timestamp>`) first. A corrupt
  snapshot leaves the DB unchanged.
- **H2 — SQLite concurrency:** `PRAGMA journal_mode=WAL` +
  `busy_timeout=5000` on every connection, `timeout=5.0` on connect, and
  retries on `OperationalError: database is locked` for writes.
- **H3 — DB validation:** the GUI validates a file (SQLite header +
  `nodes`/`edges`/`settings`/`snapshots` tables) *before* closing the
  old DB in Open DB…; the MCP server refuses to auto-create a DB unless
  `--allow-create` is passed, and errors clearly on a missing/corrupt
  file. The GUI's first run still creates a fresh DB if none exists.
- **H4 — Auto-backup before destructive actions:** a snapshot is saved
  before delete node, New Project, and restore/import. New Project keeps
  all snapshots (it no longer deletes them). Deleting a node can be
  undone with Ctrl+Z / File → Undo Delete (node + edges restored).
- **H5 — Export safety:** exports ask before overwriting, catch `OSError`
  with a message box instead of crashing, and check `pix.save()` for PNG.
- **H6 — Bounded threaded auto-import:** the scan is capped at 5000
  assets (stops with a warning), skips hidden folders/files (`.git`,
  `.vs`, `DerivedDataCache`, `Intermediate`, `Saved`, `Binaries`, …),
  skips symlinks escaping the project, inserts all new nodes in ONE
  transaction, and runs in a `QThread` worker with progress in the
  status bar instead of blocking the GUI.

**Medium**
- **M1 — MCP HTTP/SSE:** loopback-only bind by default; remote bind needs
  `--allow-remote` + `UPB_MCP_TOKEN` bearer auth (401 without it);
  `search_project` has a limit (default 50, max 200) and
  `get_project_graph` accepts an optional `limit` and reports
  `total_nodes`/`total_edges`/`truncated` + a warning.
- **M2 — Path sanitising:** node paths are normalised with `PurePosixPath`
  on save; `..`, absolute, drive and backslash paths are rejected;
  `""` is allowed only for the Game root node.
- **M3 — Markdown export escaping:** special characters and newlines in
  exported names/purposes/paths/settings are escaped.
- **M4 — LIKE escaping:** `%`, `_`, `\` in search queries are escaped
  (`ESCAPE '\'`) and the search limit applies.
- **M5 — Inspector autosave:** purpose/notes/extra save on textChanged
  with a ~500 ms debounce (the Save button is now labelled "Save now").
- **M6 — Drag writes:** node positions are written to the DB once on
  mouse-release (plus a 200 ms debounce fallback), not on every pixel move.
- **M7 — Mind Map rings:** ring radius grows with node count so crowded
  rings do not overlap, and the scene rect grows to fit the layout.
- **M8 — Board drop:** the dragged card is resolved from the drag source,
  so dropping on an empty column moves the dragged card.
- **M9 — Logging + error handling:** the `unreal_project_brain` logger
  writes to `unreal_project_brain.log` next to the DB plus the console;
  `sqlite3.Error` is caught at the DB boundary in GUI slots and MCP
  tools and surfaced as a user-facing error instead of a crash.
- **M10 — Import validation + FK:** imports validate type/status/relation
  against the allowed sets and check edge endpoints; `edges` now has
  real `FOREIGN KEY` constraints (existing DBs are migrated on open).
- **M11 — Malformed .uproject:** a malformed `.uproject` logs a warning
  and shows it in the GUI status bar instead of being silently ignored.

## Claude Code config

Copy `.mcp.json` to your Claude Code project (or `~/.claude.json` / your
global config, depending on your Claude Code version) and adjust the paths.
It must point at the **built exe** on Windows, or at `python mcp_server.py`
while developing:

```json
{
  "mcpServers": {
    "project-brain": {
      "command": "UnrealProjectBrain-MCP.exe",
      "args": ["--db", "C:/MyGame/UnrealProjectBrain.db", "--transport", "stdio"]
    },
    "unreal": {
      "command": "unreal-mcp-server",
      "args": []
    }
  }
}
```

## MainMenu test steps

1. Run `python main_gui.py`. The empty DB is seeded automatically.
2. In the GUI you should see 4 nodes: `MyGame` (Game, centre),
   `MainMenu` (Map, blue), `WBP_MainMenu` (Widget, pink),
   `BP_MainMenuGameMode` (GameMode, orange), with edges
   `MainMenu —Uses→ WBP_MainMenu` and `MainMenu —Uses→ BP_MainMenuGameMode`.
3. Switch views: **Mind Map** (Game in the centre), **Node Graph** (free canvas),
   **Board** (MainMenu card in the *To Build* column).
4. Click `MainMenu` — the Inspector shows GameMode
   `BP_MainMenuGameMode`, PlayerController `BP_MainMenuPlayerController`,
   Widgets `WBP_MainMenu` (Play / Settings / Quit) and the flow
   `Click Play -> Open Level FirstLevel…`.
5. In Claude Code, ask: *"Using the project-brain MCP, get MainMenu info and
   build it in Unreal."* Claude Code should call `get_map_info("MainMenu")`
   and `get_dependencies("MainMenu")`, then use the Unreal MCP to build it
   in `Content/Maps/MainMenu` — without you re-explaining the structure.

## MCP tools (read-only)

`get_project_overview`, `get_game_idea`, `get_folder_structure`,
`get_project_graph(limit?)`, `list_maps`, `get_map_info(map_name)`,
`list_codes`, `get_code_info(code_name)`, `get_dependencies(node_name)`,
`get_status_board`, `search_project(query, limit=50)`.
Resource: `project://structure` (full graph as JSON).
There are **no** write tools.

## Tests

All tests were run and passed on 2026-11-24 (Python 3.12, PySide6 6.8.2,
FastMCP 4.2.5) for v2, including the new security-fix regression tests:

```bash
python -m py_compile main_gui.py mcp_server.py unreal_project_brain/*.py tests/*.py
python tests/test_db_and_mcp.py
# Security-fix regressions (H1-H6, M1-M6, M8-M10, M11, M7 — needs PySide6):
QT_QPA_PLATFORM=offscreen python tests/test_security_fixes.py
# GUI offscreen smoke test (needs PySide6):
QT_QPA_PLATFORM=offscreen python tests/test_gui_offscreen.py
# Drag-to-connect + minimap (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python tests/test_canvas_features.py
# Live HTTP/SSE test: starts the real server as a subprocess, connects a
# real FastMCP Client over http://127.0.0.1:8765/mcp and /sse, lists tools
# and calls list_maps + get_map_info("MainMenu"):
python tests/test_http_live.py
```

Live-test result: HTTP connected, 11 tools, `list_maps -> ['MainMenu']`,
`get_map_info('MainMenu') -> GameMode=BP_MainMenuGameMode`,
deps `['BP_MainMenuGameMode', 'MyGame', 'WBP_MainMenu']`; SSE gave the
same result on port 8766. Canvas test result: every node has a port,
drag creates a real DB edge, duplicate/self/empty drops are rejected,
minimap paints and click-to-centre moves the view, minimap hides on Board.


## Build Windows .exe files

On **Windows 10/11** with Python 3.12:

```bat
build_windows.bat
```

or in PowerShell:

```powershell
.\build_windows.ps1
```

Produces `dist\UnrealProjectBrain.exe` (GUI, windowed) and
`dist\UnrealProjectBrain-MCP.exe` (MCP server, console).

> **Limitation:** PyInstaller builds for the OS it runs on. These scripts
> cannot produce a Windows `.exe` on Linux/macOS — run them on Windows.
> On this Linux dev VM they were not run to produce a Windows binary.

## Files

| File | What it is |
|---|---|
| `main_gui.py` | GUI entry point (Part 1) |
| `mcp_server.py` | MCP server entry point (Part 2) |
| `unreal_project_brain/db.py` | Shared SQLite layer + `seed_mainmenu` + auto-import |
| `unreal_project_brain/logging_setup.py` | Shared logger (file next to the DB + console) |
| `unreal_project_brain/models.py` | Node / Edge dataclasses, types, statuses, colours, path sanitising |
| `unreal_project_brain/theme.py` | Dark theme colours + stylesheet |
| `unreal_project_brain/canvas.py` | QGraphicsScene node graph / mind-map canvas + drag-to-connect ports |
| `unreal_project_brain/minimap.py` | Minimap widget (live overview, click-to-centre) |
| `unreal_project_brain/gui.py` | MainWindow: views, sidebar, inspector, board, minimap overlay, menus |
| `unreal_project_brain/mcp_server.py` | FastMCP server + `BrainTools` (testable, transport-free) |
| `tests/test_db_and_mcp.py` | DB + MCP tests (no GUI, no transport needed) |
| `tests/test_security_fixes.py` | v2 security-fix regression tests (H1-H6, M1-M6, M8-M10, M11, M7) |
| `tests/test_gui_offscreen.py` | GUI offscreen smoke test |
| `tests/test_canvas_features.py` | Drag-to-connect + minimap tests (offscreen) |
| `tests/test_http_live.py` | Live HTTP/SSE test (real server subprocess + real client) |
| `.mcp.json` | Claude Code config example |
| `build_windows.bat` / `.ps1` | PyInstaller build for Windows |
