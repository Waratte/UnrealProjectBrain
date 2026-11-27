"""Separate read-only MCP server for Unreal Project Brain.

No UI, no AI, no Unreal connection. It only serves the project knowledge
stored in the shared SQLite DB, via the MCP protocol.
An external client (e.g. Claude Code) connects to this server AND to the
Unreal MCP server at the same time.

Run:  python mcp_server.py --db UnrealProjectBrain.db --transport stdio
       python mcp_server.py --db UnrealProjectBrain.db --transport http --port 8765

Security (v2, M1/H3):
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

logger = get_logger("mcp_server")

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
SEARCH_DEFAULT_LIMIT = 50
SEARCH_MAX_LIMIT = 200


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
    """Plain read-only query layer — testable without any MCP transport.

    Each method opens a FRESH SQLite connection and closes it again.
    FastMCP runs tool calls on worker threads, and a sqlite3 connection
    created in one thread must not be used in another, so sharing one
    connection across calls would fail with
    "SQLite objects created in a thread can only be used in that same thread".

    allow_create=False by default (H3): the MCP server must not silently
    create an empty database when the path is wrong.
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

    @mcp.resource("project://structure")
    def project_structure() -> str:
        return json.dumps(tools.get_project_graph(), indent=2, ensure_ascii=False)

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
    parser = argparse.ArgumentParser(description="Unreal Project Brain MCP server (read-only)")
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
