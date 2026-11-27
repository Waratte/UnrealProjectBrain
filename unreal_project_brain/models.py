"""Shared data model for Unreal Project Brain.

Plain dataclasses only -- no PySide6, no FastMCP imports here, so the
DB layer and the MCP server can be used without a GUI.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath

NODE_TYPES = ["Game", "Map", "Blueprint", "Widget", "GameMode", "Character", "System", "Idea"]
STATUSES = ["Idea", "To Build", "In Progress", "Done", "Tested"]
RELATIONS = ["Uses", "Opens", "Spawns", "Owns", "Depends On"]

# Node colour by type (dark-theme palette, also used by the GUI canvas).
NODE_COLORS = {
    "Game": "#7C5CFF",
    "Map": "#4A90E2",
    "Blueprint": "#9B59B6",
    "Widget": "#E91E63",
    "GameMode": "#F39C12",
    "Character": "#27AE60",
    "System": "#95A5A6",
    "Idea": "#F1C40F",
}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Node:
    id: str = field(default_factory=new_id)
    name: str = ""
    type: str = "System"  # one of NODE_TYPES
    path: str = ""
    status: str = "Idea"  # one of STATUSES
    tags: str = ""  # comma-separated
    notes: str = ""
    purpose: str = ""
    extra: dict = field(default_factory=dict)  # type-specific fields, JSON in DB
    x: float = 0.0
    y: float = 0.0
    # Free dragging: True once the user has dragged this node by hand.
    # The Mind Map tree layout only positions nodes with pos_manual
    # False; a manual node keeps its stored x/y across every refresh,
    # resize and reload. Auto Layout (explicit) clears the flag.
    pos_manual: bool = False
    created_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_row(cls, row) -> "Node":
        # row is a sqlite3.Row (dict-like) from db.py
        extra = row["extra"] or "{}"
        try:
            extra_dict = json.loads(extra) if isinstance(extra, str) else dict(extra)
        except (ValueError, TypeError):
            extra_dict = {}
        return cls(
            id=row["id"], name=row["name"], type=row["type"], path=row["path"],
            status=row["status"], tags=row["tags"] or "", notes=row["notes"] or "",
            purpose=row["purpose"] or "", extra=extra_dict,
            x=float(row["x"] or 0.0), y=float(row["y"] or 0.0),
            # Old DBs predate the column; the migration in db.init_db
            # adds it on open, but from_row must not crash without it.
            pos_manual=bool(row["pos_manual"]) if "pos_manual" in row.keys() else False,
            created_at=row["created_at"] or "",
        )


@dataclass
class Edge:
    id: str = field(default_factory=new_id)
    from_id: str = ""
    to_id: str = ""
    relation: str = "Uses"  # one of RELATIONS

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_row(cls, row) -> "Edge":
        return cls(id=row["id"], from_id=row["from_id"], to_id=row["to_id"],
                   relation=row["relation"])


def validate_node_type(t: str) -> str:
    return t if t in NODE_TYPES else "System"


def validate_status(s: str) -> str:
    return s if s in STATUSES else "Idea"


def validate_relation(r: str) -> str:
    return r if r in RELATIONS else "Uses"


# -- node path sanitising (M2) ----------------------------------------------
# Node paths are Unreal-style content paths, always forward slashes.
# "" is allowed only for the Game root node. Everything else must be a
# relative path under Content/ or Source/ (checked by ProjectDB.validate);
# here we reject the dangerous shapes: ".." traversal, absolute paths,
# Windows drive paths and backslashes, whenever the path is stored.
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def normalize_node_path(path: str, node_type: str = "System") -> str:
    """Validate + normalise a node path. Raises ValueError if unsafe.

    Returns the normalised path (``Content//Maps//X`` -> ``Content/Maps/X``).
    ``""`` is allowed only for a Game node.
    """
    if path is None:
        raise ValueError("Node path must be a string")
    path = str(path)
    if path == "":
        if node_type == "Game":
            return ""
        raise ValueError("Node path must not be empty (only the Game root node may have no path)")
    if "\\" in path:
        raise ValueError(f"Node path must use '/' not '\\': {path!r}")
    if _DRIVE_RE.match(path) or path.startswith("/") or PurePosixPath(path).is_absolute():
        raise ValueError(f"Node path must be relative, not absolute: {path!r}")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in path.split("/")):
        raise ValueError(f"Node path must not contain '..': {path!r}")
    return "/".join(parts)
