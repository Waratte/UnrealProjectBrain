"""MCP server for Unreal Project Brain.

No UI, no AI, no Unreal connection. It serves the project knowledge
stored in the shared SQLite DB, via the MCP protocol, and (since v4)
it can also BUILD a project inside that DB from an external AI client's
instructions — so the user can later refine the result in the GUI.
An external client (e.g. Claude Code) connects to this server AND to the
Unreal MCP server at the same time.

Run:  python mcp_server.py --db UnrealProjectBrain.db --transport stdio
       python mcp_server.py --db UnrealProjectBrain.db --transport http --port 8765

Security (v2, M1/H3) + build safety (v4):
- The server NEVER auto-creates the database. If the --db file is missing
  or corrupt it exits with a clear error, unless --allow-create is passed.
- HTTP/SSE bind to 127.0.0.1 by default. Binding beyond loopback requires
  BOTH --host <non-loopback> AND --allow-remote, and a remote bind also
  requires a bearer token (env UPB_MCP_TOKEN).
- If UPB_MCP_TOKEN is set, HTTP/SSE requests without a matching
  ``Authorization: Bearer <token>`` header are rejected with 401 by a
  pure-ASGI middleware (streaming-safe, unlike BaseHTTPMiddleware).
- search_project has a LIMIT (default 50, max 200); get_project_graph
  accepts an optional limit and reports totals + truncation.
- READ tools (get_*, list_*, search_*) are open: they only read the DB.
- WRITE tools (set_project_overview, create_node, update_node,
  delete_node, create_edge, delete_edge, snapshot_project,
  validate_project, clear_project, build_project_scaffold) MODIFY the
  shared DB. They are validated, transactional (rollback on error),
  logged, and delete/clear auto-save a backup snapshot first. Only run
  this server for your own AI client (Claude Code) — never expose the
  write tools to an untrusted client. The server itself never invents
  gameplay content: the AI plans the structure from the user's
  description and calls the granular tools; build_project_scaffold only
  creates nodes the caller explicitly named.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

from .db import DEFAULT_DB_NAME, ProjectDB
from .logging_setup import get_logger, setup_logging
from .models import (
    NODE_TYPES, RELATIONS, STATUSES, Edge, Node, new_id,
    normalize_node_path,
)

logger = get_logger("mcp_server")

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
SEARCH_DEFAULT_LIMIT = 50
SEARCH_MAX_LIMIT = 200

# ---------------------------------------------------------------------------
# v4: build protocol. The server does NOT auto-generate a game from one
# string with hardcoded templates. It tells the AI HOW to build (steps,
# naming, allowed values) and gives it granular, validated write tools.
# The AI does the planning from the user's description.
# ---------------------------------------------------------------------------
BUILD_GUIDE = """# Unreal Project Brain — Build Guide (for the AI client)

You are building a project INSIDE Unreal Project Brain (a local SQLite
knowledge base), not inside Unreal Editor itself. The user will later
refine the result in the GUI. Your job: turn the user's natural-language
game description into a clean node graph in this database, following the
protocol below exactly. Do not invent gameplay systems the user did not
ask for. When in doubt, ask the user instead of guessing.

## Step 1 — Read the current state first
Call, in order:
1. `get_project_overview()` — game name, genre, idea, Unreal version, naming conventions.
2. `get_folder_structure()` — the conventional folders.
3. `get_project_graph()` — existing nodes and edges. NEVER create a node that
   already exists (same name or same path). If the project is not empty,
   extend it; do not rebuild it from scratch unless the user explicitly
   asked for a fresh project (then use `clear_project(confirm=True)`).

## Step 2 — Plan the nodes (from the user's description only)
One node per idea. One Game root node per project.
- Game — exactly one, name = the game name, path = "" (empty), status "In Progress".
- Map — one per level/menu: e.g. MainMenu, Gameplay, FirstLevel.
- Widget — one per UMG screen: e.g. WBP_MainMenu, WBP_HUD.
- GameMode — one per map that needs its own rules, e.g. BP_MainMenuGameMode.
- Blueprint — gameplay actors/systems, e.g. BP_PlayerCharacter.
- Character — the player / NPC character Blueprints.
- System — anything else (save system, audio, spawning, waves...).

## Step 3 — Naming and paths (Unreal conventions)
- Blueprint names start with `BP_`, widgets with `WBP_`.
- Map: path `Content/Maps/<Name>` — e.g. `Content/Maps/MainMenu`.
- Widget: path `Content/Blueprints/UI/WBP_<Name>`.
- GameMode: path `Content/Blueprints/System/BP_<Name>GameMode`.
- Character: path `Content/Blueprints/Player/BP_<Name>`.
- Blueprint: path `Content/Blueprints/BP_<Name>`.
- System: path `Content/Blueprints/System/<Name>`.
- Paths are relative, use `/` only, never `..`, never absolute, never a
  backslash. Only the Game root node may have an empty path.
- Statuses (only these): Idea, To Build, In Progress, Done, Tested.
  New nodes start as "To Build" unless the user says otherwise.
- Relations (only these): Uses, Opens, Spawns, Owns, Depends On.
  - Game --Owns--> every Map and top-level System.
  - Map --Uses--> its Widget and GameMode.
  - Map --Opens--> the next Map (e.g. MainMenu --Opens--> FirstLevel).
  - Map/Blueprint --Spawns--> Characters / enemies.
  - Anything --Depends On--> what it needs to work.

## Step 4 — Create, in this order
1. `set_project_overview(game_name, genre, game_idea, unreal_version)` —
   only the fields the user gave you; leave the rest unchanged.
2. Create the Game root node first (type "Game", path "").
3. Create the Maps, then Widgets, GameModes, Characters, Blueprints,
   Systems — one `create_node()` call per node. Pass `parent_name` with
   the Game root (or the owning Map) so the node is placed next to its
   parent and the Owns/Uses edge is created automatically. Put a short
   `purpose` on every node (one sentence: what it does) and any known
   details (GameMode, PlayerController, buttons, flow) in `extra` as a
   JSON object — e.g. MainMenu extra:
   {"GameMode": "BP_MainMenuGameMode",
    "PlayerController": "BP_MainMenuPlayerController",
    "Widgets": ["WBP_MainMenu"], "Buttons": ["Play", "Settings", "Quit"],
    "Flow": "Click Play -> Open Level FirstLevel."}
4. Connect anything the automatic parent edge did not cover with
   `create_edge(from_name, to_name, relation)`. No self-edges, no
   duplicate edges — the server rejects them, so read the error and fix
   your plan instead of retrying the same call.

## Step 5 — Validate and snapshot
1. Call `validate_project()`. Fix every problem it reports: connect
   orphan nodes (or delete them with `delete_node()`), resolve duplicate
   names/paths, fix invalid paths. A clean project has zero problems.
2. Call `snapshot_project(name="AI build: <game name>")` so the user can
   roll back. Never call `clear_project()` unless the user explicitly
   asked to start over — it needs `confirm=True` and it auto-backs up.

## Step 6 — Report back, briefly
List the nodes and edges you created, the validation result, and the
snapshot name. Tell the user to open the GUI to refine it. Do NOT claim
you built anything inside Unreal Editor — that is a separate step, using
the Unreal MCP server and the structure you just created here.

## Worked example — MainMenu
User: "a game with a main menu".
- set_project_overview(game_name="MyGame", genre="Menu / Adventure")
- create_node(name="MyGame", type="Game", path="", status="In Progress",
  purpose="Root node of the whole game")
- create_node(name="MainMenu", type="Map", path="Content/Maps/MainMenu",
  purpose="Main menu of the game", parent_name="MyGame", relation="Owns",
  extra={"GameMode": "BP_MainMenuGameMode",
         "PlayerController": "BP_MainMenuPlayerController",
         "Widgets": ["WBP_MainMenu"], "Buttons": ["Play", "Settings", "Quit"],
         "Flow": "Click Play -> Open Level FirstLevel. "
                 "Click Settings -> Open WBP_Settings. Click Quit -> Quit Game."})
- create_node(name="WBP_MainMenu", type="Widget",
  path="Content/Blueprints/UI/WBP_MainMenu",
  purpose="Main menu widget with Play, Settings, Quit buttons",
  parent_name="MainMenu", relation="Uses")
- create_node(name="BP_MainMenuGameMode", type="GameMode",
  path="Content/Blueprints/System/BP_MainMenuGameMode",
  purpose="GameMode for the MainMenu map", parent_name="MainMenu",
  relation="Uses")
- validate_project() -> all lists empty. snapshot_project(name="AI build: MyGame").
"""

# Default content paths by node type (v4 scaffold helper).
_DEFAULT_PATHS = {
    "Map": "Content/Maps/{name}",
    "Widget": "Content/Blueprints/UI/{name}",
    "GameMode": "Content/Blueprints/System/{name}",
    "Character": "Content/Blueprints/Player/{name}",
    "Blueprint": "Content/Blueprints/{name}",
    "System": "Content/Blueprints/System/{name}",
    "Idea": "Content/Blueprints/System/{name}",
    "Game": "",
}


def _sanitize_path_name(name: str) -> str:
    """Make a node name safe for an Unreal content path: no spaces/slashes."""
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in str(name).strip())
    cleaned = cleaned.strip("_")
    return cleaned or "NewNode"


def _default_path(name: str, node_type: str) -> str:
    """Sensible default path for a node type, honouring BP_/WBP_ prefixes."""
    clean = _sanitize_path_name(name)
    if node_type == "Widget" and not clean.startswith("WBP_"):
        clean = f"WBP_{clean}"
    if node_type in ("Blueprint", "GameMode", "Character") and not clean.startswith("BP_"):
        clean = f"BP_{clean}"
    return _DEFAULT_PATHS.get(node_type, _DEFAULT_PATHS["System"]).format(name=clean)


def _infer_type(name: str, explicit: str | None = None) -> str:
    """Infer a node type from an explicit value or a BP_/WBP_ prefix."""
    if explicit and explicit in NODE_TYPES:
        return explicit
    if name.startswith("WBP_"):
        return "Widget"
    if name.startswith("BP_") and "GameMode" in name:
        return "GameMode"
    if name.startswith("BP_"):
        return "Blueprint"
    return "System"


def _normalize_name_list(items) -> list[dict]:
    """Accept a scaffold item list as strings or {name, type, purpose} dicts."""
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append({"name": item})
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            out.append(item)
        else:
            raise ValueError(f"Scaffold items must be names or {{name, ...}} objects, got {item!r}")
    return out


def _load_fastmcp():
    """Import FastMCP only when a server is actually created.

    This keeps BrainTools importable (and testable) on machines where
    fastmcp / mcp is not installed yet.
    """
    try:
        from fastmcp import FastMCP
    except ImportError:  # fallback: the `mcp` package ships the same class
        from mcp.server.fastmcp import FastMCP  # type: ignore
    return FastMCP


def _handle_db_errors(fn):
    """MCP boundary (M9): a DB error becomes an {"error": ...} dict, not a crash."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (sqlite3.Error, FileNotFoundError, ValueError) as exc:
            logger.error("BrainTools.%s failed: %s", fn.__name__, exc)
            return {"error": f"Database error: {exc}"}
    return wrapper


class BrainTools:
    """Plain query + build layer — testable without any MCP transport.

    Each method opens a FRESH SQLite connection and closes it again.
    FastMCP runs tool calls on worker threads, and a sqlite3 connection
    created in one thread must not be used in another, so sharing one
    connection across calls would fail with
    "SQLite objects created in a thread can only be used in that same thread".

    allow_create=False by default (H3): the MCP server must not silently
    create an empty database when the path is wrong.

    v4: read tools are unchanged. Write tools (set_project_overview,
    create_node, update_node, delete_node, create_edge, delete_edge,
    snapshot_project, validate_project, clear_project,
    build_project_scaffold) modify the shared DB. They are validated,
    transactional, logged, and delete/clear auto-save a backup snapshot.
    """

    def __init__(self, db_path=None, allow_create: bool = False):
        self.db_path = str(db_path or Path.cwd() / DEFAULT_DB_NAME)
        self.allow_create = allow_create

    @contextmanager
    def _conn(self):
        db = ProjectDB(self.db_path, allow_create=self.allow_create)
        try:
            yield db
        finally:
            db.close()

    @_handle_db_errors
    def get_project_overview(self) -> dict:
        with self._conn() as db:
            s = db.get_settings()
            nodes = db.list_nodes()
            return {
                "game_name": s.get("game_name", ""),
                "genre": s.get("genre", ""),
                "unreal_version": s.get("unreal_version", ""),
                "uproject_path": s.get("uproject_path", ""),
                "naming_conventions": s.get("naming_conventions", ""),
                "global_rules": s.get("global_rules", ""),
                "node_count": len(nodes),
                "map_count": len([n for n in nodes if n.type == "Map"]),
                "folder_structure": db.get_folder_structure(),
            }

    @_handle_db_errors
    def get_game_idea(self) -> dict:
        with self._conn() as db:
            s = db.get_settings()
            return {"game_name": s.get("game_name", ""), "genre": s.get("genre", ""),
                    "game_idea": s.get("game_idea", "")}

    @_handle_db_errors
    def get_folder_structure(self) -> dict:
        with self._conn() as db:
            return db.get_folder_structure()

    @_handle_db_errors
    def get_project_graph(self, limit: int | None = None) -> dict:
        with self._conn() as db:
            return db.get_graph(limit=limit)

    @_handle_db_errors
    def list_maps(self) -> dict:
        with self._conn() as db:
            return {"maps": [n.to_dict() for n in db.list_nodes("Map")]}

    @_handle_db_errors
    def get_map_info(self, map_name: str) -> dict:
        with self._conn() as db:
            node = db.get_node_by_name(map_name)
            if not node or node.type != "Map":
                return {"error": f"Map not found: {map_name}"}
            deps = db.get_dependencies(node.id)
            return {"map": node.to_dict(), "dependencies": deps}

    @_handle_db_errors
    def list_codes(self) -> dict:
        with self._conn() as db:
            types = ("Blueprint", "Widget", "GameMode", "Character", "System")
            codes = []
            for t in types:
                codes.extend(n.to_dict() for n in db.list_nodes(t))
            return {"codes": codes}

    @_handle_db_errors
    def get_code_info(self, code_name: str) -> dict:
        with self._conn() as db:
            node = db.get_node_by_name(code_name)
            if not node:
                return {"error": f"Code not found: {code_name}"}
            deps = db.get_dependencies(node.id)
            return {"code": node.to_dict(), "dependencies": deps}

    @_handle_db_errors
    def get_dependencies(self, node_name: str) -> dict:
        with self._conn() as db:
            node = db.get_node_by_name(node_name)
            if not node:
                return {"error": f"Node not found: {node_name}"}
            return {"node": node.to_dict(), "dependencies": db.get_dependencies(node.id)}

    @_handle_db_errors
    def get_status_board(self) -> dict:
        with self._conn() as db:
            board: dict[str, list] = {}
            for n in db.list_nodes():
                board.setdefault(n.status, []).append(n.to_dict())
            return {"board": board}

    @_handle_db_errors
    def search_project(self, query: str, limit: int = SEARCH_DEFAULT_LIMIT) -> dict:
        """Search with a LIMIT (M1): default 50, max 200."""
        limit = max(1, min(int(limit), SEARCH_MAX_LIMIT))
        with self._conn() as db:
            results = [n.to_dict() for n in db.search(query, limit=limit)]
            return {"query": query, "results": results,
                    "limit": limit, "returned": len(results)}

    # -- v4: build guide ------------------------------------------------------
    def get_build_guide(self) -> dict:
        """How an AI client builds a project in this DB (the protocol)."""
        return {"guide": BUILD_GUIDE, "node_types": NODE_TYPES,
                "statuses": STATUSES, "relations": RELATIONS,
                "default_paths": _DEFAULT_PATHS}

    # -- v4: write tools (all validated, transactional, logged) --------------
    def _resolve_node(self, db, node_name=None, node_id=None):
        """Resolve a node by id (preferred) or by name; raises ValueError."""
        node = None
        if node_id:
            node = db.get_node(str(node_id))
        if node is None and node_name:
            node = db.get_node_by_name(str(node_name))
        if node is None:
            raise ValueError(f"Node not found: {node_name or node_id!r}")
        return node

    def _position_for_new_node(self, db, parent) -> tuple[float, float]:
        """Place a new node next to its parent, or on a grid if no parent."""
        if parent is not None:
            children = [d for d in db.get_dependencies(parent.id)
                        if d["direction"] == "outgoing"]
            return float(parent.x) + 320.0, float(parent.y) + len(children) * 140.0
        nodes = db.list_nodes()
        return 320.0, float(len(nodes) * 140 - 280)

    @_handle_db_errors
    def set_project_overview(self, game_name=None, genre=None, game_idea=None,
                             unreal_version=None, naming_conventions=None,
                             global_rules=None, uproject_path=None) -> dict:
        with self._conn() as db:
            settings = db.set_overview({
                "game_name": game_name, "genre": genre, "game_idea": game_idea,
                "unreal_version": unreal_version,
                "naming_conventions": naming_conventions,
                "global_rules": global_rules, "uproject_path": uproject_path})
            logger.info("set_project_overview updated: %s",
                        sorted(k for k, v in {
                            "game_name": game_name, "genre": genre,
                            "game_idea": game_idea, "unreal_version": unreal_version,
                            "naming_conventions": naming_conventions,
                            "global_rules": global_rules,
                            "uproject_path": uproject_path}.items() if v is not None))
            return {"settings": settings}

    @_handle_db_errors
    def create_node(self, name: str, type: str, path: str | None = None,
                    purpose: str = "", status: str = "To Build", tags: str = "",
                    notes: str = "", extra: dict | None = None,
                    parent_name: str | None = None,
                    relation: str = "Owns") -> dict:
        if type not in NODE_TYPES:
            raise ValueError(f"Invalid node type {type!r} (allowed: {NODE_TYPES})")
        if status not in STATUSES:
            raise ValueError(f"Invalid status {status!r} (allowed: {STATUSES})")
        if relation not in RELATIONS:
            raise ValueError(f"Invalid relation {relation!r} (allowed: {RELATIONS})")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Node name must not be empty")
        if path is None:
            path = _default_path(name, type)
        # normalize_node_path raises ValueError on .. / absolute / backslash.
        path = normalize_node_path(path, type)
        with self._conn() as db:
            parent = None
            parent_id = None
            if parent_name:
                parent = self._resolve_node(db, node_name=parent_name)
                parent_id = parent.id
            x, y = self._position_for_new_node(db, parent)
            node = Node(name=name.strip(), type=type, path=path,
                        purpose=purpose or "", status=status, tags=tags or "",
                        notes=notes or "", extra=dict(extra or {}), x=x, y=y)
            created = db.create_node_atomic(node, parent_id=parent_id,
                                            relation=relation)
            logger.info("create_node %r (%s) at %s", created.name, created.type, created.path)
            return {"node": created.to_dict(),
                    "parent": parent.to_dict() if parent else None,
                    "edge_relation": relation if parent else None}

    @_handle_db_errors
    def update_node(self, node_name: str | None = None, node_id: str | None = None,
                    name: str | None = None, type: str | None = None,
                    path: str | None = None, purpose: str | None = None,
                    status: str | None = None, tags: str | None = None,
                    notes: str | None = None, extra: dict | None = None) -> dict:
        if type is not None and type not in NODE_TYPES:
            raise ValueError(f"Invalid node type {type!r} (allowed: {NODE_TYPES})")
        if status is not None and status not in STATUSES:
            raise ValueError(f"Invalid status {status!r} (allowed: {STATUSES})")
        with self._conn() as db:
            node = self._resolve_node(db, node_name=node_name, node_id=node_id)
            if path is not None:
                # Validate against the node's (possibly new) type, so a
                # Game root may keep its empty path.
                path = normalize_node_path(path, type or node.type)
            updated = db.update_node_fields(
                node.id, name=name, type=type, path=path, purpose=purpose,
                status=status, tags=tags, notes=notes, extra=extra)
            logger.info("update_node %r", updated.name)
            return {"node": updated.to_dict()}

    @_handle_db_errors
    def delete_node(self, node_name: str | None = None,
                    node_id: str | None = None) -> dict:
        with self._conn() as db:
            node = self._resolve_node(db, node_name=node_name, node_id=node_id)
            # db.delete_node_with_backup auto-saves a backup snapshot first (H4).
            return db.delete_node_with_backup(node.id)

    @_handle_db_errors
    def create_edge(self, from_name: str, to_name: str,
                    relation: str = "Uses") -> dict:
        if relation not in RELATIONS:
            raise ValueError(f"Invalid relation {relation!r} (allowed: {RELATIONS})")
        with self._conn() as db:
            src = self._resolve_node(db, node_name=from_name)
            dst = self._resolve_node(db, node_name=to_name)
            edge = db.add_edge(Edge(from_id=src.id, to_id=dst.id, relation=relation))
            logger.info("create_edge %r --%s--> %r", src.name, relation, dst.name)
            return {"edge": edge.to_dict(), "from": src.name, "to": dst.name}

    @_handle_db_errors
    def delete_edge(self, from_name: str, to_name: str,
                    relation: str | None = None) -> dict:
        with self._conn() as db:
            src = self._resolve_node(db, node_name=from_name)
            dst = self._resolve_node(db, node_name=to_name)
            removed = db.delete_edge_by_ids(src.id, dst.id, relation=relation)
            if removed == 0:
                return {"error": f"No edge found: {from_name} -> {to_name}"
                        + (f" ({relation})" if relation else ""),
                        "removed": 0}
            logger.info("delete_edge %r -> %r (%d removed)", src.name, dst.name, removed)
            return {"removed": removed, "from": src.name, "to": dst.name}

    @_handle_db_errors
    def snapshot_project(self, name: str | None = None) -> dict:
        with self._conn() as db:
            snap_id = db.save_snapshot(name or f"Snapshot {len(db.list_snapshots()) + 1}")
            logger.info("snapshot_project %s (%s)", name or snap_id, snap_id)
            return {"snapshot_id": snap_id, "name": name or snap_id}

    @_handle_db_errors
    def validate_project(self) -> dict:
        with self._conn() as db:
            problems = db.validate()
            total = sum(len(v) for v in problems.values())
            return {"problems": problems, "total": total, "clean": total == 0}

    @_handle_db_errors
    def clear_project(self, confirm: bool = False) -> dict:
        if confirm is not True:
            return {"error": "clear_project requires confirm=True. "
                    "This deletes all nodes and edges (a backup snapshot "
                    "is saved first, and snapshots are kept)."}
        with self._conn() as db:
            result = db.clear_project()
            logger.warning("clear_project confirmed: %s", result["cleared"])
            return result

    @_handle_db_errors
    def build_project_scaffold(self, game_name: str, description: str = "",
                               maps: list | None = None,
                               systems: list | None = None) -> dict:
        """Thin helper (optional): set overview, Game root, and ONLY the
        maps/systems the caller explicitly named. It never invents
        gameplay content beyond those names — the granular tools are the
        primary build path; see get_build_guide()."""
        if not isinstance(game_name, str) or not game_name.strip():
            raise ValueError("game_name must not be empty")
        map_items = _normalize_name_list(maps)
        system_items = _normalize_name_list(systems)
        with self._conn() as db:
            db.set_overview({"game_name": game_name.strip(),
                             "game_idea": description or ""})
            game = db.get_node_by_name(game_name.strip())
            if game is None:
                game = db.create_node_atomic(
                    Node(name=game_name.strip(), type="Game", path="",
                         status="In Progress",
                         purpose=description or f"Root node of {game_name.strip()}",
                         x=0.0, y=0.0))
            created: list[dict] = []

            def _make(item: dict, default_type: str):
                name = item["name"]
                # Explicit type wins; otherwise infer from the BP_/WBP_
                # prefix, falling back to the caller's default (Map for
                # maps, System for systems). The old code passed the
                # default as "explicit", so WBP_HUD stayed a System.
                explicit = item.get("type")
                if explicit in NODE_TYPES:
                    ntype = explicit
                elif default_type == "Map":
                    ntype = "Map"
                else:
                    ntype = _infer_type(name, None)
                path = item.get("path") or _default_path(name, ntype)
                node = Node(name=name, type=ntype, path=path,
                            purpose=item.get("purpose", ""),
                            status=item.get("status", "To Build"),
                            extra=dict(item.get("extra") or {}),
                            x=0.0, y=0.0)
                x, y = self._position_for_new_node(db, game)
                node.x, node.y = x, y
                made = db.create_node_atomic(node, parent_id=game.id, relation="Owns")
                created.append(made.to_dict())
                return made

            for item in map_items:
                _make(item, "Map")
            for item in system_items:
                _make(item, "System")
            logger.info("build_project_scaffold %r: %d nodes created",
                        game_name, len(created))
            return {"game": game.to_dict(), "created": created,
                    "description": description or ""}


class BearerAuthMiddleware:
    """Pure-ASGI bearer-token middleware for HTTP/SSE (M1).

    Rejects requests without ``Authorization: Bearer <token>`` with 401.
    Pure ASGI (not BaseHTTPMiddleware) so SSE streaming is not buffered.
    """

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        auth = headers.get(b"authorization", b"").decode("latin-1", "ignore")
        if auth != f"Bearer {self.token}":
            body = b'{"error": "unauthorized: missing or invalid bearer token"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def create_server(db_path=None, allow_create: bool = False, token: str | None = None):
    FastMCP = _load_fastmcp()
    tools = BrainTools(db_path, allow_create=allow_create)
    # Token is enforced at the HTTP layer (see main()); stdio needs none.
    # It is accepted here so callers can pass it explicitly in future.
    _ = token
    mcp = FastMCP("unreal-project-brain")

    @mcp.tool()
    def get_project_overview() -> dict:
        return tools.get_project_overview()

    @mcp.tool()
    def get_game_idea() -> dict:
        return tools.get_game_idea()

    @mcp.tool()
    def get_folder_structure() -> dict:
        return tools.get_folder_structure()

    @mcp.tool()
    def get_project_graph(limit: int | None = None) -> dict:
        return tools.get_project_graph(limit=limit)

    @mcp.tool()
    def list_maps() -> dict:
        return tools.list_maps()

    @mcp.tool()
    def get_map_info(map_name: str) -> dict:
        return tools.get_map_info(map_name)

    @mcp.tool()
    def list_codes() -> dict:
        return tools.list_codes()

    @mcp.tool()
    def get_code_info(code_name: str) -> dict:
        return tools.get_code_info(code_name)

    @mcp.tool()
    def get_dependencies(node_name: str) -> dict:
        return tools.get_dependencies(node_name)

    @mcp.tool()
    def get_status_board() -> dict:
        return tools.get_status_board()

    @mcp.tool()
    def search_project(query: str, limit: int = SEARCH_DEFAULT_LIMIT) -> dict:
        return tools.search_project(query, limit=limit)

    @mcp.tool()
    def get_build_guide() -> dict:
        return tools.get_build_guide()

    @mcp.tool()
    def set_project_overview(game_name: str | None = None, genre: str | None = None,
                             game_idea: str | None = None, unreal_version: str | None = None,
                             naming_conventions: str | None = None,
                             global_rules: str | None = None,
                             uproject_path: str | None = None) -> dict:
        return tools.set_project_overview(
            game_name=game_name, genre=genre, game_idea=game_idea,
            unreal_version=unreal_version, naming_conventions=naming_conventions,
            global_rules=global_rules, uproject_path=uproject_path)

    @mcp.tool()
    def create_node(name: str, type: str, path: str | None = None,
                    purpose: str = "", status: str = "To Build", tags: str = "",
                    notes: str = "", extra: dict | None = None,
                    parent_name: str | None = None, relation: str = "Owns") -> dict:
        return tools.create_node(name=name, type=type, path=path, purpose=purpose,
                                 status=status, tags=tags, notes=notes, extra=extra,
                                 parent_name=parent_name, relation=relation)

    @mcp.tool()
    def update_node(node_name: str | None = None, node_id: str | None = None,
                    name: str | None = None, type: str | None = None,
                    path: str | None = None, purpose: str | None = None,
                    status: str | None = None, tags: str | None = None,
                    notes: str | None = None, extra: dict | None = None) -> dict:
        return tools.update_node(node_name=node_name, node_id=node_id, name=name,
                                 type=type, path=path, purpose=purpose, status=status,
                                 tags=tags, notes=notes, extra=extra)

    @mcp.tool()
    def delete_node(node_name: str | None = None, node_id: str | None = None) -> dict:
        return tools.delete_node(node_name=node_name, node_id=node_id)

    @mcp.tool()
    def create_edge(from_name: str, to_name: str, relation: str = "Uses") -> dict:
        return tools.create_edge(from_name=from_name, to_name=to_name, relation=relation)

    @mcp.tool()
    def delete_edge(from_name: str, to_name: str, relation: str | None = None) -> dict:
        return tools.delete_edge(from_name=from_name, to_name=to_name, relation=relation)

    @mcp.tool()
    def snapshot_project(name: str | None = None) -> dict:
        return tools.snapshot_project(name=name)

    @mcp.tool()
    def validate_project() -> dict:
        return tools.validate_project()

    @mcp.tool()
    def clear_project(confirm: bool = False) -> dict:
        return tools.clear_project(confirm=confirm)

    @mcp.tool()
    def build_project_scaffold(game_name: str, description: str = "",
                               maps: list | None = None,
                               systems: list | None = None) -> dict:
        return tools.build_project_scaffold(game_name=game_name,
                                            description=description,
                                            maps=maps, systems=systems)

    @mcp.resource("project://structure")
    def project_structure() -> str:
        return json.dumps(tools.get_project_graph(), indent=2, ensure_ascii=False)

    @mcp.resource("project://build-guide")
    def project_build_guide() -> str:
        return tools.get_build_guide()["guide"]

    return mcp


def _run_http(mcp, transport: str, host: str, port: int, token: str | None):
    """Run HTTP/SSE via uvicorn so the bearer middleware can be applied."""
    import uvicorn
    from starlette.middleware import Middleware

    middleware = None
    if token:
        middleware = [Middleware(BearerAuthMiddleware, token=token)]
        logger.info("Bearer-token auth enabled for %s transport", transport)
    path = "/mcp" if transport == "http" else "/sse"
    app = mcp.http_app(path=path, middleware=middleware, transport=transport)
    logger.info("Serving MCP over %s on %s:%d%s", transport, host, port, path)
    uvicorn.run(app, host=host, port=port, log_level="info")


def main(argv=None):
    setup_logging()
    parser = argparse.ArgumentParser(
        description="Unreal Project Brain MCP server (read tools + v4 build/write tools)")
    parser.add_argument("--db", default=None, help="Path to UnrealProjectBrain.db")
    parser.add_argument("--transport", choices=["stdio", "http", "sse"], default="stdio")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1",
                        help="Bind host for http/sse (default 127.0.0.1, loopback only)")
    parser.add_argument("--allow-create", action="store_true",
                        help="Allow auto-creating the DB file if it does not exist")
    parser.add_argument("--allow-remote", action="store_true",
                        help="Allow binding beyond loopback (requires a bearer token, see below)")
    args = parser.parse_args(argv)
    db_path = args.db or str(Path.cwd() / "UnrealProjectBrain.db")
    token = os.environ.get("UPB_MCP_TOKEN") or None

    if args.transport in ("http", "sse"):
        # M1: never bind beyond loopback unless explicitly allowed AND token-protected.
        if args.host not in LOOPBACK_HOSTS and not args.allow_remote:
            parser.error(
                f"refusing to bind {args.transport} to non-loopback host {args.host!r} "
                "without --allow-remote (default is 127.0.0.1)")
        if args.host not in LOOPBACK_HOSTS and not token:
            parser.error(
                "remote bind requires a bearer token: set UPB_MCP_TOKEN "
                "and pass --allow-remote")
    # H3: fail fast with a clear error if the DB is missing/corrupt and
    # --allow-create was not passed.
    try:
        if Path(db_path).is_file():
            from .db import validate_db_file
            validate_db_file(db_path)
        elif not args.allow_create:
            parser.error(
                f"database file not found: {db_path}. Create it in the GUI first, "
                "or pass --allow-create.")
    except ValueError as exc:
        parser.error(str(exc))

    mcp = create_server(db_path, allow_create=args.allow_create, token=token)
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        _run_http(mcp, args.transport, args.host, args.port, token)


if __name__ == "__main__":
    main()
