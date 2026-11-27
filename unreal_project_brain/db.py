"""Shared SQLite layer for Unreal Project Brain.

Both the GUI app and the MCP server use this module and the same
``UnrealProjectBrain.db`` file. No GUI / MCP imports here.

Security fixes (v2):
- H1: restore/import validates the whole payload BEFORE deleting
  anything, runs in ONE transaction with rollback, and auto-saves a
  backup snapshot first. A corrupt snapshot leaves the DB unchanged.
- H2: WAL journal + busy_timeout on every connection, connect
  timeout=5.0, retry on "database is locked".
- H3: validate_db_file() checks the SQLite header + expected tables
  before a DB is opened; the MCP server refuses to auto-create a DB.
- M2: node paths are normalised/rejected via models.normalize_node_path.
- M3: Markdown export escapes special characters / newlines.
- M4: search escapes LIKE wildcards and applies a LIMIT.
- M10: import validates types/statuses/relations + edge endpoints,
  and edges has real FOREIGN KEY constraints (migrated for old DBs).
- H6/M11: auto-import is capped, skips hidden/cache/symlink-escaping
  files, inserts in ONE transaction, and warns (logs) on a malformed
  .uproject instead of silently passing.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from pathlib import Path

from .logging_setup import get_logger, setup_logging
from .models import (
    NODE_TYPES, RELATIONS, STATUSES, Edge, Node, new_id, normalize_node_path,
    now_iso, validate_node_type, validate_relation, validate_status,
)

logger = get_logger("db")

DEFAULT_DB_NAME = "UnrealProjectBrain.db"
EXPECTED_TABLES = ("nodes", "edges", "settings", "snapshots")
_SQLITE_HEADER = b"SQLite format 3\x00"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'System',
    path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Idea',
    tags TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    extra TEXT NOT NULL DEFAULT '{}',
    x REAL NOT NULL DEFAULT 0,
    y REAL NOT NULL DEFAULT 0,
    pos_manual INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS edges (
    id TEXT PRIMARY KEY,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT 'Uses',
    FOREIGN KEY (from_id) REFERENCES nodes(id) ON DELETE CASCADE,
    FOREIGN KEY (to_id) REFERENCES nodes(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "game_name": "MyGame",
    "genre": "",
    "game_idea": "",
    "unreal_version": "5.5",
    "uproject_path": "",
    "naming_conventions": "All Blueprints start with BP_. All Maps are in Content/Maps.",
    "global_rules": "",
}

# H6: auto-import bounds.
MAX_AUTO_IMPORT_ASSETS = 5000
AUTO_IMPORT_SKIP_DIRS = {
    ".git", ".vs", ".idea", "__pycache__",
    "DerivedDataCache", "Intermediate", "Saved", "Binaries",
}


def validate_db_file(path: str | os.PathLike) -> None:
    """Validate a DB file before it is opened (H3).

    Raises FileNotFoundError if the file is missing, ValueError if it is
    not a SQLite file, is corrupt, or lacks the expected tables.
    """
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(
            f"Database file not found: {p}. Refusing to create it automatically; "
            "open it from the GUI first run, or pass --allow-create to the MCP server.")
    if p.stat().st_size < 100:
        raise ValueError(f"Database file is too small to be a SQLite database: {p}")
    with open(p, "rb") as f:
        header = f.read(16)
    if header != _SQLITE_HEADER:
        raise ValueError(f"File is not a SQLite database (bad header): {p}")
    conn = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True, timeout=5.0)
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = sorted(set(EXPECTED_TABLES) - tables)
        if missing:
            raise ValueError(f"Database {p} is missing expected tables: {missing}")
        for table in EXPECTED_TABLES:
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    except sqlite3.Error as exc:
        raise ValueError(f"Database file is corrupt or unreadable: {p} ({exc})") from exc
    finally:
        conn.close()


def _is_locked(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()


def escape_like(query: str) -> str:
    """Escape LIKE wildcards (M4): backslash first, then % and _."""
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _md_escape(text: str) -> str:
    """Escape Markdown special characters and newlines (M3)."""
    if text is None:
        return ""
    s = str(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    out = []
    for ch in s:
        if ch in "\\`*_{}[]()#+-.!|":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_import_payload(data) -> tuple[list[dict], list[dict], dict]:
    """Validate a whole import/restore payload BEFORE anything is deleted (H1/M10).

    Returns (cleaned_nodes, cleaned_edges, settings). Raises ValueError
    with a clear message on the first problem found. Nothing here touches
    the database, so a corrupt payload leaves the DB unchanged.
    """
    if not isinstance(data, dict):
        raise ValueError("Import data must be a JSON object (dict), "
                         f"got {type(data).__name__}")
    raw_nodes = data.get("nodes", [])
    raw_edges = data.get("edges", [])
    raw_settings = data.get("settings", {})
    if not isinstance(raw_nodes, list):
        raise ValueError("'nodes' must be a list")
    if not isinstance(raw_edges, list):
        raise ValueError("'edges' must be a list")
    if not isinstance(raw_settings, dict):
        raise ValueError("'settings' must be an object")

    nodes: list[dict] = []
    seen_ids: set[str] = set()
    for i, nd in enumerate(raw_nodes):
        if not isinstance(nd, dict):
            raise ValueError(f"nodes[{i}] must be an object")
        node_id = nd.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError(f"nodes[{i}] is missing a non-empty string 'id'")
        if node_id in seen_ids:
            raise ValueError(f"Duplicate node id in import: {node_id!r}")
        seen_ids.add(node_id)
        name = nd.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"nodes[{i}] (id={node_id!r}) is missing a non-empty string 'name'")
        ntype = nd.get("type", "System")
        if ntype not in NODE_TYPES:
            raise ValueError(f"nodes[{i}] {name!r}: invalid type {ntype!r} "
                             f"(allowed: {NODE_TYPES})")
        status = nd.get("status", "Idea")
        if status not in STATUSES:
            raise ValueError(f"nodes[{i}] {name!r}: invalid status {status!r} "
                             f"(allowed: {STATUSES})")
        path = nd.get("path", "")
        if not isinstance(path, str):
            raise ValueError(f"nodes[{i}] {name!r}: 'path' must be a string")
        try:
            path = normalize_node_path(path, ntype)
        except ValueError as exc:
            raise ValueError(f"nodes[{i}] {name!r}: {exc}") from exc
        for key in ("tags", "notes", "purpose"):
            if key in nd and not isinstance(nd[key], str):
                raise ValueError(f"nodes[{i}] {name!r}: {key!r} must be a string")
        extra = nd.get("extra", {})
        if not isinstance(extra, dict):
            raise ValueError(f"nodes[{i}] {name!r}: 'extra' must be an object")
        x, y = nd.get("x", 0.0), nd.get("y", 0.0)
        if not _is_number(x) or not _is_number(y):
            raise ValueError(f"nodes[{i}] {name!r}: 'x'/'y' must be numbers")
        created_at = nd.get("created_at", "")
        if not isinstance(created_at, str):
            raise ValueError(f"nodes[{i}] {name!r}: 'created_at' must be a string")
        nodes.append({
            "id": node_id, "name": name, "type": ntype, "path": path,
            "status": status, "tags": nd.get("tags", "") or "",
            "notes": nd.get("notes", "") or "",
            "purpose": nd.get("purpose", "") or "", "extra": extra,
            "x": float(x), "y": float(y), "created_at": created_at,
        })

    edges: list[dict] = []
    seen_edge_ids: set[str] = set()
    seen_triples: set[tuple] = set()
    for i, ed in enumerate(raw_edges):
        if not isinstance(ed, dict):
            raise ValueError(f"edges[{i}] must be an object")
        edge_id = ed.get("id")
        if not isinstance(edge_id, str) or not edge_id.strip():
            raise ValueError(f"edges[{i}] is missing a non-empty string 'id'")
        if edge_id in seen_edge_ids:
            raise ValueError(f"Duplicate edge id in import: {edge_id!r}")
        seen_edge_ids.add(edge_id)
        from_id, to_id = ed.get("from_id"), ed.get("to_id")
        if not isinstance(from_id, str) or not from_id:
            raise ValueError(f"edges[{i}] is missing a non-empty string 'from_id'")
        if not isinstance(to_id, str) or not to_id:
            raise ValueError(f"edges[{i}] is missing a non-empty string 'to_id'")
        if from_id == to_id:
            raise ValueError(f"edges[{i}]: edge from a node to itself ({from_id!r})")
        if from_id not in seen_ids or to_id not in seen_ids:
            raise ValueError(
                f"edges[{i}]: endpoint does not exist in the imported nodes "
                f"(from_id={from_id!r}, to_id={to_id!r})")
        relation = ed.get("relation", "Uses")
        if relation not in RELATIONS:
            raise ValueError(f"edges[{i}]: invalid relation {relation!r} "
                             f"(allowed: {RELATIONS})")
        triple = (from_id, to_id, relation)
        if triple in seen_triples:
            raise ValueError(f"edges[{i}]: duplicate edge {from_id!r} --{relation}--> {to_id!r}")
        seen_triples.add(triple)
        edges.append({"id": edge_id, "from_id": from_id, "to_id": to_id,
                      "relation": relation})

    settings: dict[str, str] = {}
    for key, value in raw_settings.items():
        if not isinstance(key, str):
            raise ValueError(f"settings keys must be strings, got {key!r}")
        if value is None:
            settings[key] = ""
        elif isinstance(value, str):
            settings[key] = value
        elif isinstance(value, (int, float, bool)):
            settings[key] = str(value)
        else:
            raise ValueError(f"settings[{key!r}] must be a string/number, "
                             f"got {type(value).__name__}")
    return nodes, edges, settings


class ProjectDB:
    """Thin wrapper around a SQLite file. One instance per process."""

    def __init__(self, db_path: str | os.PathLike | None = None, allow_create: bool = True):
        self.db_path = str(db_path or Path.cwd() / DEFAULT_DB_NAME)
        setup_logging(Path(self.db_path).parent / "unreal_project_brain.log")
        path = Path(self.db_path)
        if path.is_file():
            # H3: never open a corrupt / wrong file blindly.
            validate_db_file(path)
        elif not allow_create:
            raise FileNotFoundError(
                f"Database file not found: {path}. The MCP server refuses to "
                "auto-create a database; create it in the GUI first, or pass "
                "--allow-create.")
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5.0)
        self.conn.row_factory = sqlite3.Row
        # H2: WAL + busy timeout on EVERY connection.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.init_db()

    def close(self):
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    # -- write helpers (H2 retry on "database is locked") -------------------
    def _retry_locked(self, fn, attempts: int = 4):
        for attempt in range(attempts):
            try:
                return fn()
            except sqlite3.OperationalError as exc:
                if _is_locked(exc) and attempt < attempts - 1:
                    logger.warning("Database is locked, retrying (%d/%d)",
                                   attempt + 1, attempts - 1)
                    time.sleep(0.1 * (2 ** attempt))
                    continue
                raise

    def _write(self, sql: str, params=()):
        """Execute one write statement + commit, retrying on lock."""
        def _do():
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur
        return self._retry_locked(_do)

    def _commit(self):
        self._retry_locked(self.conn.commit)

    # -- schema / settings -------------------------------------------------
    def init_db(self):
        self.conn.executescript(SCHEMA)
        self._migrate_edges_fk()
        self._migrate_pos_manual()
        for key, value in DEFAULT_SETTINGS.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
        self.conn.commit()
        self._verify_schema()

    def _verify_schema(self):
        tables = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = sorted(set(EXPECTED_TABLES) - tables)
        if missing:
            raise ValueError(f"Database {self.db_path} is missing tables: {missing}")

    def _migrate_edges_fk(self):
        """Add real FOREIGN KEYs to edges for DBs created before v2 (M10)."""
        row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='edges'").fetchone()
        if not row or "FOREIGN KEY" in (row[0] or "").upper():
            return
        logger.info("Migrating edges table to add FOREIGN KEY constraints")
        try:
            with self.conn:
                self.conn.execute("ALTER TABLE edges RENAME TO edges_old")
                self.conn.execute(
                    "CREATE TABLE edges ("
                    " id TEXT PRIMARY KEY,"
                    " from_id TEXT NOT NULL,"
                    " to_id TEXT NOT NULL,"
                    " relation TEXT NOT NULL DEFAULT 'Uses',"
                    " FOREIGN KEY (from_id) REFERENCES nodes(id) ON DELETE CASCADE,"
                    " FOREIGN KEY (to_id) REFERENCES nodes(id) ON DELETE CASCADE)")
                self.conn.execute(
                    "INSERT INTO edges(id,from_id,to_id,relation)"
                    " SELECT id,from_id,to_id,relation FROM edges_old")
                self.conn.execute("DROP TABLE edges_old")
        except sqlite3.Error as exc:
            # e.g. pre-existing broken edges would violate the FK on copy.
            # Leave the old table in place and keep working; add_edge still
            # checks endpoints in Python.
            logger.warning("Edges FK migration failed, keeping old schema: %s", exc)

    def _migrate_pos_manual(self):
        """Add pos_manual to nodes for DBs created before free dragging.

        Old nodes get 0 (not manually placed), so they keep falling
        back to the tidy tree layout in Mind Map view.
        """
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(nodes)")}
        if "pos_manual" in cols:
            return
        logger.info("Migrating nodes table to add pos_manual")
        self.conn.execute(
            "ALTER TABLE nodes ADD COLUMN pos_manual INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str):
        self._write(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value or ""))

    def get_settings(self) -> dict:
        rows = self.conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}

    # -- nodes --------------------------------------------------------------
    def add_node(self, node: Node) -> Node:
        node.type = validate_node_type(node.type)
        node.status = validate_status(node.status)
        if not isinstance(node.name, str) or not node.name.strip():
            raise ValueError("Node name must not be empty")
        node.path = normalize_node_path(node.path, node.type)
        self._write(
            "INSERT INTO nodes(id,name,type,path,status,tags,notes,purpose,extra,x,y,pos_manual,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (node.id, node.name, node.type, node.path, node.status, node.tags,
             node.notes, node.purpose, json.dumps(node.extra or {}),
             node.x, node.y, 1 if node.pos_manual else 0, node.created_at))
        return node

    def update_node(self, node: Node) -> Node:
        node.type = validate_node_type(node.type)
        node.status = validate_status(node.status)
        if not isinstance(node.name, str) or not node.name.strip():
            raise ValueError("Node name must not be empty")
        node.path = normalize_node_path(node.path, node.type)
        self._write(
            "UPDATE nodes SET name=?,type=?,path=?,status=?,tags=?,notes=?,purpose=?,"
            "extra=?,x=?,y=?,pos_manual=? WHERE id=?",
            (node.name, node.type, node.path, node.status, node.tags,
             node.notes, node.purpose, json.dumps(node.extra or {}),
             node.x, node.y, 1 if node.pos_manual else 0, node.id))
        return node

    def delete_node(self, node_id: str):
        def _do():
            with self.conn:
                self.conn.execute("DELETE FROM edges WHERE from_id=? OR to_id=?",
                                  (node_id, node_id))
                self.conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
        self._retry_locked(_do)

    def get_node(self, node_id: str) -> Node | None:
        row = self.conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
        return Node.from_row(row) if row else None

    def get_node_by_name(self, name: str) -> Node | None:
        row = self.conn.execute(
            "SELECT * FROM nodes WHERE lower(name)=lower(?) LIMIT 1", (name,)).fetchone()
        return Node.from_row(row) if row else None

    def get_node_by_path(self, path: str) -> Node | None:
        row = self.conn.execute(
            "SELECT * FROM nodes WHERE path=? LIMIT 1", (path,)).fetchone()
        return Node.from_row(row) if row else None

    def set_overview(self, fields: dict) -> dict:
        """Update only the provided overview settings (v4 build tools)."""
        allowed = {"game_name", "genre", "game_idea", "unreal_version",
                   "naming_conventions", "global_rules", "uproject_path"}
        updated = {}
        for key, value in (fields or {}).items():
            if value is None or key not in allowed:
                continue
            self.set_setting(key, str(value))
            updated[key] = str(value)
        return self.get_settings()

    def create_node_atomic(self, node: Node, parent_id: str | None = None,
                           relation: str = "Owns") -> Node:
        """Insert a node (+ optional edge to a parent) in ONE transaction (v4).

        Rejects a duplicate name (case-insensitive) or duplicate non-empty
        path with a clear ValueError instead of silently overwriting.
        The node is validated the same way as add_node() (type/status/path).
        """
        node.type = validate_node_type(node.type)
        node.status = validate_status(node.status)
        if not isinstance(node.name, str) or not node.name.strip():
            raise ValueError("Node name must not be empty")
        node.path = normalize_node_path(node.path, node.type)
        relation = validate_relation(relation)
        if self.get_node_by_name(node.name) is not None:
            raise ValueError(f"A node named {node.name!r} already exists")
        if node.path and self.get_node_by_path(node.path) is not None:
            raise ValueError(f"A node with path {node.path!r} already exists")
        if parent_id is not None and self.get_node(parent_id) is None:
            raise ValueError(f"Parent node not found: {parent_id!r}")
        if parent_id is not None and parent_id == node.id:
            raise ValueError("A node cannot be its own parent")

        def _apply():
            with self.conn:
                self.conn.execute(
                    "INSERT INTO nodes(id,name,type,path,status,tags,notes,purpose,"
                    "extra,x,y,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (node.id, node.name, node.type, node.path, node.status,
                     node.tags, node.notes, node.purpose,
                     json.dumps(node.extra or {}), node.x, node.y,
                     node.created_at))
                if parent_id is not None:
                    self.conn.execute(
                        "INSERT INTO edges(id,from_id,to_id,relation) VALUES (?,?,?,?)",
                        (new_id(), parent_id, node.id, relation))
        self._retry_locked(_apply)
        return node

    def update_node_fields(self, node_id: str, **fields) -> Node:
        """Update only the provided fields of a node (v4 build tools).

        Re-validates type/status/path and rejects a duplicate name/path
        (excluding this node itself).
        """
        node = self.get_node(node_id)
        if node is None:
            raise ValueError(f"Node not found: {node_id!r}")
        allowed = {"name", "type", "path", "status", "tags", "notes",
                   "purpose", "extra"}
        for key, value in fields.items():
            if value is None or key not in allowed:
                continue
            if key == "extra" and not isinstance(value, dict):
                raise ValueError("'extra' must be an object")
            if key in ("name", "type", "path", "status", "tags", "notes", "purpose") \
                    and not isinstance(value, str):
                raise ValueError(f"{key!r} must be a string")
            setattr(node, key, value)
        if not node.name.strip():
            raise ValueError("Node name must not be empty")
        other = self.get_node_by_name(node.name)
        if other is not None and other.id != node.id:
            raise ValueError(f"A node named {node.name!r} already exists")
        if node.path:
            other = self.get_node_by_path(node.path)
            if other is not None and other.id != node.id:
                raise ValueError(f"A node with path {node.path!r} already exists")
        return self.update_node(node)

    def delete_node_with_backup(self, node_id: str) -> dict:
        """Auto-backup snapshot, then delete a node + its edges (v4/H4)."""
        node = self.get_node(node_id)
        if node is None:
            raise ValueError(f"Node not found: {node_id!r}")
        edges = [e.to_dict() for e in self.list_edges()
                 if e.from_id == node_id or e.to_id == node_id]
        backup_id = self._auto_backup(f"delete node {node.name}")
        self.delete_node(node_id)
        logger.info("Deleted node %r (%d edges removed), backup %s",
                    node.name, len(edges), backup_id)
        return {"node": node.to_dict(), "edges_removed": edges,
                "backup_snapshot_id": backup_id}

    def delete_edge_by_ids(self, from_id: str, to_id: str,
                           relation: str | None = None) -> int:
        """Delete edge(s) between two nodes; returns how many were removed."""
        if relation is not None:
            relation = validate_relation(relation)

        def _do():
            if relation is not None:
                cur = self.conn.execute(
                    "DELETE FROM edges WHERE from_id=? AND to_id=? AND relation=?",
                    (from_id, to_id, relation))
            else:
                cur = self.conn.execute(
                    "DELETE FROM edges WHERE from_id=? AND to_id=?",
                    (from_id, to_id))
            self.conn.commit()
            return cur.rowcount
        return self._retry_locked(_do)

    def clear_project(self) -> dict:
        """Clear all nodes + edges, keeping snapshots and settings (v4).

        Auto-saves a backup snapshot first. The caller must confirm
        explicitly (BrainTools.clear_project requires confirm=True).
        """
        backup_id = self._auto_backup("clear project")
        before = {"nodes": len(self.list_nodes()), "edges": len(self.list_edges())}

        def _apply():
            with self.conn:
                self.conn.execute("DELETE FROM edges")
                self.conn.execute("DELETE FROM nodes")
        self._retry_locked(_apply)
        logger.info("Project cleared (was %s), backup %s", before, backup_id)
        return {"cleared": before, "backup_snapshot_id": backup_id}

    def list_nodes(self, node_type: str | None = None) -> list[Node]:
        if node_type:
            rows = self.conn.execute(
                "SELECT * FROM nodes WHERE type=? ORDER BY name", (node_type,)).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM nodes ORDER BY name").fetchall()
        return [Node.from_row(r) for r in rows]

    # -- edges --------------------------------------------------------------
    def add_edge(self, edge: Edge) -> Edge:
        edge.relation = validate_relation(edge.relation)
        if self.get_node(edge.from_id) is None or self.get_node(edge.to_id) is None:
            raise ValueError("Cannot create edge: one endpoint does not exist")
        if edge.from_id == edge.to_id:
            raise ValueError("Cannot create edge from a node to itself")
        existing = self.conn.execute(
            "SELECT id FROM edges WHERE from_id=? AND to_id=? AND relation=?",
            (edge.from_id, edge.to_id, edge.relation)).fetchone()
        if existing:
            return Edge.from_row(self.conn.execute(
                "SELECT * FROM edges WHERE id=?", (existing["id"],)).fetchone())
        self._write(
            "INSERT INTO edges(id,from_id,to_id,relation) VALUES (?,?,?,?)",
            (edge.id, edge.from_id, edge.to_id, edge.relation))
        return edge

    def delete_edge(self, edge_id: str):
        self._write("DELETE FROM edges WHERE id=?", (edge_id,))

    def list_edges(self) -> list[Edge]:
        rows = self.conn.execute("SELECT * FROM edges").fetchall()
        return [Edge.from_row(r) for r in rows]

    def get_dependencies(self, node_id: str) -> list[dict]:
        """All nodes directly connected to node_id, in either direction."""
        out = []
        for e in self.list_edges():
            other_id, direction = None, None
            if e.from_id == node_id:
                other_id, direction = e.to_id, "outgoing"
            elif e.to_id == node_id:
                other_id, direction = e.from_id, "incoming"
            if other_id is None:
                continue
            other = self.get_node(other_id)
            if other:
                out.append({"node": other.to_dict(), "relation": e.relation,
                            "direction": direction, "edge_id": e.id})
        return out

    # -- graph / search / validation ---------------------------------------
    def get_graph(self, limit: int | None = None) -> dict:
        """Full graph; with limit, nodes/edges are truncated (M1).

        Always includes total_nodes / total_edges / truncated / warning so
        callers can tell a truncated graph from a complete one.
        """
        nodes = [n.to_dict() for n in self.list_nodes()]
        edges = [e.to_dict() for e in self.list_edges()]
        total_nodes, total_edges = len(nodes), len(edges)
        truncated = False
        warning = None
        if limit is not None:
            limit = max(1, min(int(limit), 1000))
            if total_nodes > limit or total_edges > limit:
                truncated = True
                warning = (f"Graph truncated to {limit} nodes/edges "
                           f"(total: {total_nodes} nodes, {total_edges} edges). "
                           "Pass a larger limit to see the whole graph.")
            nodes, edges = nodes[:limit], edges[:limit]
        return {"nodes": nodes, "edges": edges, "settings": self.get_settings(),
                "total_nodes": total_nodes, "total_edges": total_edges,
                "truncated": truncated, "warning": warning}

    def search(self, query: str, limit: int = 50) -> list[Node]:
        """LIKE search with wildcard escaping (M4) and a LIMIT (M1)."""
        limit = max(1, min(int(limit), 200))
        q = f"%{escape_like(str(query).lower())}%"
        rows = self.conn.execute(
            "SELECT * FROM nodes WHERE lower(name) LIKE ? ESCAPE '\\'"
            " OR lower(purpose) LIKE ? ESCAPE '\\'"
            " OR lower(notes) LIKE ? ESCAPE '\\'"
            " OR lower(tags) LIKE ? ESCAPE '\\'"
            " OR lower(path) LIKE ? ESCAPE '\\'"
            " ORDER BY name LIMIT ?", (q, q, q, q, q, limit)).fetchall()
        return [Node.from_row(r) for r in rows]

    def get_folder_structure(self) -> dict:
        """Nested dict built from node paths, e.g. Content/Maps/MainMenu."""
        tree: dict = {}
        for node in self.list_nodes():
            if not node.path:
                continue
            parts = [p for p in node.path.replace("\\", "/").split("/") if p]
            cur = tree
            for part in parts[:-1]:
                cur = cur.setdefault(part, {})
            cur.setdefault(parts[-1], {"__node__": node.name, "__type__": node.type})
        # Also include the conventional Content folders even when empty.
        for folder in ("Content/Maps", "Content/Blueprints/Player",
                       "Content/Blueprints/UI", "Content/Blueprints/System",
                       "Content/Characters", "Source/MyGame"):
            parts = folder.split("/")
            cur = tree
            for part in parts:
                cur = cur.setdefault(part, {})
        return tree

    def validate(self) -> dict:
        """Return validation problems. Empty lists mean the project is clean."""
        nodes = self.list_nodes()
        edges = self.list_edges()
        ids = {n.id for n in nodes}
        problems: dict[str, list] = {
            "orphan_nodes": [], "duplicate_names": [],
            "broken_edges": [], "invalid_paths": [],
        }
        connected = set()
        for e in edges:
            connected.add(e.from_id)
            connected.add(e.to_id)
            if e.from_id not in ids or e.to_id not in ids:
                problems["broken_edges"].append(e.to_dict())
        # A node is an orphan if it has no edges and is not the Game node.
        for n in nodes:
            if n.type != "Game" and n.id not in connected:
                problems["orphan_nodes"].append(n.to_dict())
        seen: dict[str, list] = {}
        for n in nodes:
            seen.setdefault(n.name.lower(), []).append(n.name)
        for name, names in seen.items():
            if len(names) > 1:
                problems["duplicate_names"].append(name)
        for n in nodes:
            if n.path and not (n.path.startswith("Content/") or n.path.startswith("Source/")):
                problems["invalid_paths"].append(n.to_dict())
        return problems

    # -- snapshots / export / import ----------------------------------------
    def save_snapshot(self, name: str) -> str:
        snap_id = new_id()
        data = json.dumps(self.get_graph())
        self._write(
            "INSERT INTO snapshots(id,name,created_at,data) VALUES (?,?,?,?)",
            (snap_id, name, now_iso(), data))
        return snap_id

    def _auto_backup(self, reason: str) -> str | None:
        """Save a backup snapshot before a destructive action (H1/H4).

        Never raises: a failed backup must not block the action itself,
        but it is logged loudly.
        """
        try:
            snap_id = self.save_snapshot(
                f"auto-backup before {reason} {now_iso()}")
            logger.info("Auto-backup snapshot saved (%s): %s", reason, snap_id)
            return snap_id
        except sqlite3.Error as exc:
            logger.error("Auto-backup before %s FAILED: %s", reason, exc)
            return None

    def list_snapshots(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id,name,created_at FROM snapshots ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def restore_snapshot(self, snap_id: str):
        row = self.conn.execute(
            "SELECT data FROM snapshots WHERE id=?", (snap_id,)).fetchone()
        if not row:
            raise ValueError(f"Snapshot not found: {snap_id}")
        try:
            data = json.loads(row["data"])
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"Snapshot {snap_id} is corrupt (not valid JSON): {exc}. "
                "The database was left unchanged.") from exc
        self.import_data(data, reason="restore")

    def export_json(self) -> str:
        return json.dumps(self.get_graph(), indent=2, ensure_ascii=False)

    def export_markdown(self) -> str:
        s = self.get_settings()
        lines = [f"# {_md_escape(s.get('game_name', 'MyGame'))}", "",
                 f"Genre: {_md_escape(s.get('genre', ''))}  |  "
                 f"Unreal {_md_escape(s.get('unreal_version', ''))}", "",
                 "## Game idea", _md_escape(s.get("game_idea", "")), "",
                 "## Naming conventions", _md_escape(s.get("naming_conventions", "")), "",
                 "## Maps"]
        for n in self.list_nodes("Map"):
            lines.append(f"- **{_md_escape(n.name)}** (`{_md_escape(n.path)}`) — "
                         f"{_md_escape(n.status)} — {_md_escape(n.purpose)}")
        lines += ["", "## Codes / Blueprints"]
        for n in self.list_nodes():
            if n.type in ("Blueprint", "Widget", "GameMode", "Character", "System"):
                lines.append(f"- **{_md_escape(n.name)}** ({_md_escape(n.type)}, "
                             f"`{_md_escape(n.path)}`) — {_md_escape(n.status)} — "
                             f"{_md_escape(n.purpose)}")
        lines += ["", "## Connections"]
        by_id = {n.id: n.name for n in self.list_nodes()}
        for e in self.list_edges():
            lines.append(f"- {_md_escape(by_id.get(e.from_id, '?'))} "
                         f"--{_md_escape(e.relation)}--> {_md_escape(by_id.get(e.to_id, '?'))}")
        return "\n".join(lines) + "\n"

    def import_data(self, data: dict, reason: str = "import"):
        """Replace the whole graph from an import/restore payload (H1/M10).

        1. Validate the WHOLE payload first (raises ValueError, DB untouched).
        2. Auto-save a backup snapshot.
        3. Apply nodes/edges/settings in ONE transaction; any failure
           rolls everything back. Plain INSERT (not OR IGNORE) is used so
           constraint violations fail loudly instead of silently dropping rows.
        """
        nodes, edges, settings = validate_import_payload(data)
        self._auto_backup(reason)

        def _apply():
            with self.conn:
                self.conn.execute("DELETE FROM edges")
                self.conn.execute("DELETE FROM nodes")
                for key, value in settings.items():
                    self.conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))
                for n in nodes:
                    self.conn.execute(
                        "INSERT INTO nodes(id,name,type,path,status,tags,notes,purpose,"
                        "extra,x,y,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (n["id"], n["name"], n["type"], n["path"], n["status"],
                         n["tags"], n["notes"], n["purpose"],
                         json.dumps(n["extra"]), n["x"], n["y"], n["created_at"]))
                for e in edges:
                    self.conn.execute(
                        "INSERT INTO edges(id,from_id,to_id,relation) VALUES (?,?,?,?)",
                        (e["id"], e["from_id"], e["to_id"], e["relation"]))
        self._retry_locked(_apply)

    # -- auto-import from a real Unreal project -----------------------------
    def auto_import_from_unreal(self, uproject_path: str | os.PathLike,
                                progress_cb=None) -> dict:
        """Scan <project>/Content for .umap / .uasset files and create nodes (H6).

        Does not parse Unreal binary files -- it uses filenames and folder
        paths, which is exactly what the project-brain needs. Existing nodes
        with the same path are left alone.

        Bounded: at most MAX_AUTO_IMPORT_ASSETS assets, hidden folders/files
        (.git, .vs, DerivedDataCache, Intermediate, Saved, Binaries, ...) and
        symlinks escaping the project are skipped. All new nodes are
        inserted in ONE transaction (one commit, not one per asset).
        progress_cb(done, total, name) is called periodically if given.
        """
        uproject = Path(uproject_path)
        project_dir = uproject.parent if uproject.suffix == ".uproject" else uproject
        project_resolved = project_dir.resolve()
        content = project_dir / "Content"
        if not content.is_dir():
            raise ValueError(f"Content folder not found under {project_dir}")
        warnings: list[str] = []
        self.set_setting("uproject_path", str(uproject))
        if uproject.suffix == ".uproject" and uproject.is_file():
            try:
                meta = json.loads(uproject.read_text(encoding="utf-8"))
                if meta.get("EngineAssociation"):
                    self.set_setting("unreal_version", str(meta["EngineAssociation"]))
            except (ValueError, OSError) as exc:
                # M11: never silently pass on a malformed .uproject.
                msg = (f"Warning: .uproject file {uproject} is malformed "
                       f"({exc}); EngineAssociation was not read.")
                warnings.append(msg)
                logger.warning(msg)
        existing_paths = {n.path for n in self.list_nodes()}

        # -- Phase 1: collect candidates (bounded, guarded) -----------------
        candidates: list[tuple[str, str, str]] = []  # (rel_no_ext, name, suffix)
        scanned = 0
        skipped = 0
        capped = False
        for root, dirs, files in os.walk(content):
            # Skip hidden / cache / build folders, and symlinked dirs.
            dirs[:] = [d for d in dirs
                       if d not in AUTO_IMPORT_SKIP_DIRS and not d.startswith(".")
                       and not (Path(root) / d).is_symlink()]
            for fname in sorted(files):
                if capped:
                    break
                fpath = Path(root) / fname
                if fname.startswith("."):
                    skipped += 1
                    continue
                if fpath.suffix not in (".umap", ".uasset"):
                    continue
                if fpath.is_symlink():
                    try:
                        target = fpath.resolve(strict=True)
                    except OSError:
                        skipped += 1
                        continue
                    if not target.is_relative_to(project_resolved):
                        skipped += 1
                        logger.warning("Skipping symlink escaping the project: %s", fpath)
                        continue
                    if not target.is_file():
                        skipped += 1
                        continue
                scanned += 1
                rel = fpath.relative_to(project_dir).as_posix()  # Content/Maps/X.umap
                path = rel.rsplit(".", 1)[0]  # strip extension
                candidates.append((path, fpath.stem, fpath.suffix))
                if progress_cb and scanned % 25 == 0:
                    progress_cb(scanned, 0, fname)
                if len(candidates) >= MAX_AUTO_IMPORT_ASSETS:
                    capped = True
                    warnings.append(
                        f"Import capped at {MAX_AUTO_IMPORT_ASSETS} assets; "
                        "remaining assets were not scanned.")
                    logger.warning("Auto-import capped at %d assets", MAX_AUTO_IMPORT_ASSETS)
                    break
            if capped:
                dirs[:] = []
                break

        # -- Phase 2: insert all new nodes in ONE transaction ---------------
        to_create = []
        for path, name, suffix in candidates:
            if path in existing_paths:
                continue
            existing_paths.add(path)
            if suffix == ".umap":
                ntype, status = "Map", "To Build"
            elif name.startswith("WBP_"):
                ntype, status = "Widget", "To Build"
            elif name.startswith("BP_") and "GameMode" in name:
                ntype, status = "GameMode", "To Build"
            elif name.startswith("BP_"):
                ntype, status = "Blueprint", "To Build"
            else:
                ntype, status = "System", "Idea"
            to_create.append((name, ntype, path, status))

        created = 0

        def _insert_all():
            nonlocal created
            with self.conn:
                for i, (name, ntype, path, status) in enumerate(to_create):
                    node = Node(name=name, type=ntype, path=path, status=status,
                                purpose=f"Auto-imported from {path}",
                                x=(i % 6) * 220.0, y=(i // 6) * 140.0)
                    self.conn.execute(
                        "INSERT INTO nodes(id,name,type,path,status,tags,notes,purpose,"
                        "extra,x,y,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (node.id, node.name, node.type, node.path, node.status,
                         node.tags, node.notes, node.purpose,
                         json.dumps(node.extra or {}), node.x, node.y,
                         node.created_at))
                    created += 1
                    if progress_cb and created % 25 == 0:
                        progress_cb(created, len(to_create), name)

        self._retry_locked(_insert_all)
        if progress_cb:
            progress_cb(created, len(to_create), "done")
        return {"created": created, "content_folder": str(content),
                "scanned": scanned, "skipped": skipped, "capped": capped,
                "warnings": warnings}


def seed_mainmenu(db: ProjectDB) -> dict:
    """Seed the canonical MainMenu test case. Idempotent: clears old seed nodes first."""
    for name in ("MyGame", "MainMenu", "WBP_MainMenu", "BP_MainMenuGameMode"):
        old = db.get_node_by_name(name)
        if old:
            db.delete_node(old.id)
    db.set_setting("game_name", "MyGame")
    db.set_setting("genre", "Menu / Adventure")
    db.set_setting("game_idea", "A game whose main menu leads the player into the first level.")
    db.set_setting("unreal_version", "5.5")

    game = db.add_node(Node(name="MyGame", type="Game", path="",
                            status="In Progress", purpose="Root node of the whole game",
                            extra={"genre": "Menu / Adventure"}, x=0.0, y=0.0))
    main_menu = db.add_node(Node(
        name="MainMenu", type="Map", path="Content/Maps/MainMenu", status="To Build",
        purpose="Main menu of the game",
        extra={
            "GameMode": "BP_MainMenuGameMode",
            "PlayerController": "BP_MainMenuPlayerController",
            "Widgets": ["WBP_MainMenu"],
            "Buttons": ["Play", "Settings", "Quit"],
            "Flow": "Click Play -> Open Level FirstLevel. "
                    "Click Settings -> Open WBP_Settings. "
                    "Click Quit -> Quit Game.",
            "Lighting": "Soft warm lighting, no gameplay actors.",
            "Camera": "Fixed menu camera",
            "Music": "",
        },
        x=320.0, y=0.0))
    widget = db.add_node(Node(
        name="WBP_MainMenu", type="Widget", path="Content/Blueprints/UI/WBP_MainMenu",
        status="To Build", purpose="Main menu widget with Play, Settings, Quit buttons",
        extra={"Buttons": ["Play", "Settings", "Quit"]}, x=640.0, y=-120.0))
    gamemode = db.add_node(Node(
        name="BP_MainMenuGameMode", type="GameMode",
        path="Content/Blueprints/System/BP_MainMenuGameMode",
        status="To Build", purpose="GameMode for the MainMenu map",
        extra={"PlayerController": "BP_MainMenuPlayerController"}, x=640.0, y=120.0))
    db.add_edge(Edge(from_id=main_menu.id, to_id=widget.id, relation="Uses"))
    db.add_edge(Edge(from_id=main_menu.id, to_id=gamemode.id, relation="Uses"))
    db.add_edge(Edge(from_id=game.id, to_id=main_menu.id, relation="Owns"))
    return {"game": game.to_dict(), "main_menu": main_menu.to_dict(),
            "widget": widget.to_dict(), "gamemode": gamemode.to_dict()}
