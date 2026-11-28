# Unreal Project Brain

Two separate Python programs, one shared local SQLite database.
No AI inside either program. No direct connection to Unreal from either program.

- **Part 1 — GUI app** (`main_gui.py`): a dark, visual desktop app you open and edit.
  Mind Map / Node Graph / Board views of the same data, not plain text forms.
  Drag from a node's purple port (right edge) onto another node to connect
  them; a minimap in the bottom-right of the canvas shows the whole graph
  and click-to-centre pans the main view.
- **Part 2 — MCP server** (`mcp_server.py`): a separate MCP server.
  It serves the project knowledge stored by the GUI — and, since v4,
  it can also BUILD a project inside that DB from an AI client's
  instructions (see "Building a project with AI via MCP" below).
  Transports: stdio (default, for Claude Code), HTTP (Streamable HTTP,
  `/mcp`) and SSE (`/sse`) — all three were tested live, see Tests below.

## Building a project with AI via MCP (v4)

Tell the AI what game you want, in plain language, and it builds the
project structure inside Unreal Project Brain — you refine it afterwards
in the GUI. The AI does the planning; the server only provides the
protocol (`project://build-guide` / `get_build_guide()`) and validated
write tools. It never invents systems you did not ask for.

Example prompt to Claude Code (copy-paste, then describe your game):

```text
Using the project-brain MCP server, build my game in Unreal Project
Brain. First read the build guide (resource project://build-guide),
then read the current project with get_project_overview and
get_project_graph. My game: [describe it here — e.g. "Space Shooter:
the player ship fights waves of enemies. Maps: MainMenu and Gameplay.
HUD widget, player character, enemy spawner."]
Create the Game root, the maps, widgets, GameModes, characters and
systems it needs, connect them, then call validate_project, fix any
problems, and snapshot_project. Do not build anything in Unreal yet —
I will refine the structure in the GUI first.
```

Claude Code workflow, step by step:
1. `get_build_guide()` — the exact protocol: read state, plan nodes,
   naming (`BP_`, `WBP_`, `Content/Maps/...`), allowed types/statuses/
   relations, create, connect, validate, snapshot. Includes a worked
   MainMenu example.
2. `get_project_overview()` + `get_folder_structure()` +
   `get_project_graph()` — current state; never duplicate an existing node.
3. `set_project_overview(...)` — only the fields you described.
4. `create_node(name, type, path, purpose, status, parent_name, relation)`
   — one call per node; `parent_name` places it next to its parent and
   creates the edge automatically. `create_edge(from_name, to_name,
   relation)` for the rest.
5. `validate_project()` — fix every problem (orphans, duplicates, bad paths).
6. `snapshot_project(name="AI build: <game>")` — so you can roll back.
7. Open the GUI — it auto-reloads (2 s watcher) and shows the AI's
   graph for you to refine.

Write tools (all validated, transactional with rollback, logged;
delete/clear auto-save a backup snapshot first):
`set_project_overview`, `create_node`, `update_node`, `delete_node`,
`create_edge`, `delete_edge`, `snapshot_project`, `validate_project`,
`clear_project(confirm=True)` — without `confirm=True` it refuses —
and `build_project_scaffold(game_name, description, maps, systems)`,
a thin optional helper that only creates the Game root plus exactly
the maps/systems you named, with sensible default paths. The granular
tools above are the primary path.

> **Warning:** write tools change the shared DB. Run this server only
> for your own AI client. Read tools stay open; HTTP/SSE still bind to
> `127.0.0.1` by default and need `UPB_MCP_TOKEN` + `--allow-remote`
> for any non-loopback bind. The GUI notices external (AI) changes
> within ~2 seconds and reloads without losing your selection/view/zoom.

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

## UI/UX rebuild — XMind-style Node section (v3)

The Node Graph / Mind Map in v2 looked broken in the user's screenshot:
tiny empty nodes far right, no labels, long diagonal edges, a huge
empty canvas, and a left panel taking a third of the window. Root
causes, all fixed and regression-tested in
`tests/test_xmind_layout.py`:

- **Empty nodes:** `NodeItem._build` created the title/type/path as
  bare locals. PySide garbage-collects a `QGraphicsItem` wrapper with
  no Python reference, deleting the underlying C++ item — so every
  node rendered as an empty rectangle. All child items are now kept
  in `NodeItem._texts` / named attributes, and the test asserts every
  card's title and type/status text survives.
- **Tiny nodes:** `_fit_view` fitted the fixed 2400×1600 scene rect,
  so the 190 px cards rendered at 0.26× zoom (~49 px, ~3 px text).
  Fit is now to the *content* bounding rect, capped at 100% zoom
  (220 px cards render at 220 px on a 1600×1000 window), and the
  scene rect grows/shrinks with the content.
- **Diagonal edges:** edges were straight centre-to-centre lines.
  They are now smooth cubic Bézier branches from one node's edge
  to the facing edge of the next, with a pill label at the midpoint.
- **XMind layout:** Mind Map is now a proper logic chart — Game
  central topic, level-1 branches split left/right balanced by
  subtree size, deeper levels stay on their parent's side, parents
  sit on the vertical midpoint of their children, siblings never
  overlap, orphans go in a labelled row below the tree. Double-click
  a branch (or Collapse all / Expand all) collapses/expands it, with
  a ▾/▸ badge on branch nodes.
- **Left panel:** the Project dock is now fixed to 280–340 px
  (was ~530 px); template buttons are in a 3×2 grid instead of one
  row; the Validation list is capped at 170 px so the folder tree
  is no longer cut off; tree items carry the node id (no more label
  parsing) and show the full name as a tooltip.
- **Zoom/pan:** refreshes no longer reset the view (zoom is stable
  across saves); zoom is clamped to 0.2–2.0×; toolbar has Fit,
  100%, Auto Layout, Collapse all and Expand all. New nodes are
  created at the centre of the visible view, not stacked at (0,0);
  Graph mode de-overlaps nodes that are stacked on one spot.
- Node cards are now 220×88 with a type-coloured header strip,
  a status dot, and elided title/path so long names never overflow.

## Icon

The icon is the violet brain-of-connected-nodes artwork on dark navy
(assets/icon.png, 512x512, converted from assets/icon-source.webp).
The white background behind it is removed: the rounded tile's corners
are transparent, so the icon blends into any background. The GUI window
uses it via `unreal_project_brain/icon.py` (`get_app_icon()` —
failure-safe, the app still starts if the file is missing), and
`assets/icon.ico` holds the 16/32/48/256 px sizes for the Windows exe.
`assets/icon-source.webp` is the original generated artwork the
PNG/ICO were converted from. The binaries are also stored as base64
text (`icon.png.b64`, `icon.ico.b64`); `get_icon_path()` decodes that
form to a temp cache if the binary is missing, and
`tools/decode_icon.py` restores the binaries (the build scripts and
both `.spec` files run it automatically). Both PyInstaller specs
bundle the icon files as data and both set `icon='assets/icon.ico'`
for their exe, so the GUI exe and the MCP exe show the icon in
Explorer; see `tests/test_icon.py`.

## Responsive layout

The whole window adapts when resized (minimum size 760×540):

- **Docks:** the Project dock and the Inspector take a proportional
  share of the window width (22% / 24%, clamped to 220–340 px and
  240–360 px), so the canvas gets the rest. Dragging a dock border by
  hand is respected — the proportional sizing only runs when the
  window width itself changes.
- **Canvas:** while the graph is in fit mode, a resize re-fits it
  (debounced ~150 ms, so dragging an edge does not thrash layout):
  the full graph stays visible at small sizes and the canvas fills
  the space at large sizes. Zoom is capped at 100% on fit, so nodes
  stay 220×88 and readable. A manually zoomed/panned view is never
  yanked back by a resize.
- **Toolbar:** the buttons live in a horizontally scrolling row, so
  at narrow widths they scroll instead of being clipped.
- **Inspector:** scrolls vertically, so its bottom buttons (Save now,
  Delete node) stay reachable at small heights; fields stretch to
  the panel width.
- **Board:** each column keeps a 150 px minimum width and the board
  scrolls horizontally instead of crushing the columns.
- **Minimap:** scales with the canvas viewport (~18% of its width,
  120–220 px) instead of a fixed 200×140.

See `tests/test_responsive.py` (10 tests: viewport growth, graph
visibility, inspector/toolbar/board scrolling, rapid resizes,
manual-zoom preservation, minimap and dock scaling).

## Navigation (XMind-style)

Keyboard and mouse navigation on the canvas (also listed in the app
under Help → Keyboard shortcuts…). Shortcuts only fire when the
canvas itself has focus — typing in the search box or the Inspector
is unaffected (Delete in a text field still deletes a character,
arrows still move the text cursor).

| Keys / gesture | What it does |
|---|---|
| → | First child (or next sibling when there is no child) |
| ← | Parent |
| ↑ / ↓ | Previous / next sibling |
| Tab | Create a child of the selected node (and edit its name) |
| Enter | Edit the selected node's title in the Inspector |
| Delete | Delete the selected node (asks first, Ctrl+Z undoes it) |
| Esc | Clear the selection (in the search box: close search, back to canvas) |
| Space + drag | Pan the canvas freely in any direction (or middle-mouse drag) |
| Ctrl + mouse wheel | Zoom around the cursor (plain wheel scrolls) |
| + / - | Zoom in / out |
| 0 | Fit the whole graph |
| F (or Ctrl+Shift+F) | Zoom to the selected node |
| Ctrl+F, then Enter / Shift+Enter | Focus search, then next / previous match |
| Click a node in the Project tree | Centre it on the canvas and select it |
| Click / drag the minimap | Jump the main view to that area |
| Double-click a branch | Collapse / expand it (Mind Map) |
| Drag from a node's purple port | Connect it to another node |
| Double-click empty canvas | Create a node there |

Notes: with no selection, any arrow key selects the Game root first.
Navigation works in Mind Map and Node Graph alike (it follows the
logical tree, not the screen geometry). A manual zoom or pan leaves
fit mode, so a later window resize never yanks the view back.

**Free dragging:** drag any node with the mouse and it follows the
cursor in any direction — up, down, left, right, diagonal — in both
views, with its edges staying connected live during the drag. The
position is saved to the database the moment you release the mouse
and survives refresh, window resize, collapse/expand and reopening
the project. The tidy tree layout is only the default: dragging a
node marks it as hand-placed, and only the explicit **Auto Layout**
button puts it back on the tree. See `tests/test_free_drag.py`.

**No jumps while dragging:** a drag can no longer teleport the node.
Refits (from the Inspector opening or a window resize) and project
reloads/refreshes wait until the mouse is released and then run —
before, a refit mid-drag flung the node +437 px (or +2975 px on a
resize), and a reload mid-drag deleted the item under the cursor so
the node snapped back to its last saved position. Drag commits are
also recorded as the app's own writes, so the external-change watcher
no longer mistakes them for an AI edit and reloads. See
`tests/test_drag_jump.py`.

**Free panning:** hold the middle mouse button (or Space) and drag —
the canvas pans freely in any direction, at any zoom, in both views,
with the content following the cursor. The pan is clamped to about
one viewport past the content, so you can never get lost in empty
void, and the minimap viewport rectangle follows live. It works even
when the drag starts on top of a node (the press never selects or
moves the node). See `tests/test_pan.py`.

See `tests/test_navigation.py` (19 tests: arrow parent/child/sibling
moves, Tab child, Enter edit, Delete, Esc, Ctrl+wheel, +/-/0,
Space+drag, middle-drag, zoom-to-selection, minimap click, tree
double-click, search cycling).

## Look and feel

Dark theme, but rich — XMind / Obsidian / Linear style. All colours
live in one place: `unreal_project_brain/theme.py` (chrome palette
and the stylesheet) and the `NODE_COLORS` / `RELATION_COLORS` /
`STATUS_COLORS` dicts in `unreal_project_brain/models.py`. Nothing
else in the app hard-codes a hex colour.

- **Node types** — each type has its own hue: Game violet, Map sky
  blue, Blueprint orchid, Widget rose, GameMode amber, Character
  emerald, System steel blue-grey, Idea lime. The colour shows as
  the card border, the header strip, the type word on the card, and
  the row in the Project tree.
- **Statuses** — Idea soft violet, To Build sky blue, In Progress
  amber, Done emerald, Tested bright cyan. Shown as the status dot
  on the card, the status word on the card, and the dot in the Board
  column headers.
- **Relations** — Uses violet, Opens sky blue, Spawns emerald, Owns
  amber, Depends On rose. Each edge is drawn in its relation's
  colour, with a label pill tinted the same way.
- **Chrome** — panels sit on a slightly raised surface with hairline
  borders; inputs and buttons have 8 px rounded corners and a violet
  focus ring; the active view button is filled deep violet; the
  Inspector's Save button is the primary action and Delete is
  red-outlined; scrollbars are rounded and brighten on hover; the
  canvas has a subtle dot grid. Selected nodes get an accent border
  with a soft glow, and hovering a node lightens its card.
- Every palette colour is bright enough to read on its dark surface
  (WCAG-AA, checked by `tests/test_theme.py`); white text only ever
  sits on the deep `accent_fill`, never on the bright accent.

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

## MCP tools

Read tools (unchanged): `get_project_overview`, `get_game_idea`,
`get_folder_structure`, `get_project_graph(limit?)`, `list_maps`,
`get_map_info(map_name)`, `list_codes`, `get_code_info(code_name)`,
`get_dependencies(node_name)`, `get_status_board`,
`search_project(query, limit=50)`.
Resources: `project://structure` (full graph as JSON),
`project://build-guide` (v4, the AI build protocol).

Write tools (v4 — see "Building a project with AI via MCP"):
`get_build_guide`, `set_project_overview`, `create_node`,
`update_node`, `delete_node`, `create_edge`, `delete_edge`,
`snapshot_project`, `validate_project`, `clear_project(confirm=True)`,
`build_project_scaffold`. Total: 22 tools (11 read + 11 build).

## Tests

All tests were run and passed on 2026-11-24 (Python 3.12, PySide6 6.8.2,
FastMCP 4.2.5) for v2, including the new security-fix regression tests:

```bash
python -m py_compile main_gui.py mcp_server.py unreal_project_brain/*.py tests/*.py
python tests/test_db_and_mcp.py
# v4 MCP build tests: guide, AI build workflow, rejections, scaffold,
# FastMCP Client (22 tools), GUI auto-reload (needs PySide6):
QT_QPA_PLATFORM=offscreen python tests/test_mcp_build.py
# Security-fix regressions (H1-H6, M1-M6, M8-M10, M11, M7 — needs PySide6):
QT_QPA_PLATFORM=offscreen python tests/test_security_fixes.py
# GUI offscreen smoke test (needs PySide6):
QT_QPA_PLATFORM=offscreen python tests/test_gui_offscreen.py
# App icon tests — icon.png 512x512, icon.ico sizes, get_icon_path(),
# MainWindow window icon (needs PySide6 + Pillow, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_icon.py -v
# Responsive layout tests — viewport growth, graph visibility,
# inspector/toolbar/board scrolling, rapid resizes, manual-zoom
# preservation, minimap + dock scaling (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_responsive.py -v
# XMind-style navigation tests — arrow parent/child/sibling moves,
# Tab child, Enter edit, Delete, Esc, Ctrl+wheel, +/-/0, Space+drag,
# middle-drag, zoom-to-selection, minimap click, tree double-click,
# search cycling (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_navigation.py -v
# Free 2D node dragging — diagonal drags in both views, edges stay
# connected, positions survive refresh/resize/reload, Auto Layout
# resets, old DBs migrate (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_free_drag.py -v
# Free 2D canvas panning — middle-drag and Space+drag pan in both
# axes at any zoom, both views, nodes/edges untouched, minimap
# follows, pan clamped to content (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_pan.py -v
# No node jumps while dragging — refit/reload/refresh mid-drag are
# deferred until release, drag commits do not trigger the watcher
# (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_drag_jump.py -v
# Look and feel — palette valid + distinct + readable (WCAG contrast),
# stylesheet built from the palette, canvas items use the palette
# (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_theme.py -v
# Drag-to-connect + minimap (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python tests/test_canvas_features.py
# XMind layout + UI/UX regressions (needs PySide6, offscreen):
QT_QPA_PLATFORM=offscreen python tests/test_xmind_layout.py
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
| `tests/test_responsive.py` | Responsive layout tests (offscreen) |
| `tests/test_navigation.py` | XMind-style navigation tests (offscreen) |
| `tests/test_free_drag.py` | Free 2D node dragging tests (offscreen) |
| `tests/test_pan.py` | Free 2D canvas panning tests (offscreen) |
| `tests/test_drag_jump.py` | No node jumps while dragging tests (offscreen) |
| `tests/test_theme.py` | Look-and-feel / palette tests (offscreen) |
| `tests/test_canvas_features.py` | Drag-to-connect + minimap tests (offscreen) |
| `tests/test_xmind_layout.py` | XMind layout + UI/UX regressions (offscreen) |
| `tests/test_http_live.py` | Live HTTP/SSE test (real server subprocess + real client) |
| `.mcp.json` | Claude Code config example |
| `build_windows.bat` / `.ps1` | PyInstaller build for Windows |
