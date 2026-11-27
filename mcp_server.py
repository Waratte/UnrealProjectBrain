#!/usr/bin/env python3
"""Entry point for the Unreal Project Brain MCP server (Part 2, separate process).

Usage:
    python mcp_server.py --db UnrealProjectBrain.db --transport stdio
    python mcp_server.py --db UnrealProjectBrain.db --transport http --port 8765

The server never auto-creates the DB unless --allow-create is passed.
HTTP/SSE bind to 127.0.0.1 by default; a non-loopback --host needs
--allow-remote AND a bearer token (env UPB_MCP_TOKEN).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from unreal_project_brain.mcp_server import main

if __name__ == "__main__":
    main()
