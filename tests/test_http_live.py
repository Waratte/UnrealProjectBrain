"""Live HTTP/SSE transport test for the MCP server (real subprocess + real client).

Run from the repo root:
    python tests/test_http_live.py
Starts mcp_server.py as a subprocess on a local port, connects a real
FastMCP Client over HTTP (Streamable HTTP, /mcp) and over SSE (/sse),
lists tools and calls list_maps / get_map_info("MainMenu"), verifies the
JSON, then stops the server. Exits non-zero if any step fails.
"""
import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unreal_project_brain.db import ProjectDB, seed_mainmenu


def _wait_port(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


async def _check_client(url, label):
    from fastmcp import Client

    async with Client(url) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools)
        print(f"{label}: connected to {url}, {len(names)} tools: {names}")
        assert len(names) == 22, names  # 11 read tools + 11 v4 build tools
        assert "get_map_info" in names and "list_maps" in names
        assert "get_build_guide" in names and "create_node" in names \
            and "validate_project" in names
        maps = await client.call_tool("list_maps", {})
        # fastmcp returns CallToolResult; .data holds the structured content
        maps_data = maps.data if hasattr(maps, "data") else json.loads(maps.content[0].text)
        assert isinstance(maps_data, dict), maps_data
        assert [m["name"] for m in maps_data["maps"]] == ["MainMenu"], maps_data
        print(f"{label}: list_maps -> {[m['name'] for m in maps_data['maps']]}")
        info = await client.call_tool("get_map_info", {"map_name": "MainMenu"})
        info_data = info.data if hasattr(info, "data") else json.loads(info.content[0].text)
        assert "error" not in info_data, info_data
        m = info_data["map"]
        assert m["path"] == "Content/Maps/MainMenu", m
        assert m["extra"]["GameMode"] == "BP_MainMenuGameMode", m["extra"]
        assert "Open Level FirstLevel" in m["extra"]["Flow"], m["extra"]
        dep_names = sorted(d["node"]["name"] for d in info_data["dependencies"])
        assert "WBP_MainMenu" in dep_names and "BP_MainMenuGameMode" in dep_names, dep_names
        print(f"{label}: get_map_info('MainMenu') -> GameMode={m['extra']['GameMode']}, "
              f"deps={dep_names}")
        missing = await client.call_tool("get_map_info", {"map_name": "Nope"})
        missing_data = missing.data if hasattr(missing, "data") else json.loads(missing.content[0].text)
        assert missing_data.get("error", "").startswith("Map not found"), missing_data
        print(f"{label}: get_map_info('Nope') -> error as expected")
    return True


def run():
    tmp = tempfile.mkdtemp()
    db_path = str(Path(tmp) / "http-test.db")
    db = ProjectDB(db_path)
    seed_mainmenu(db)
    db.close()
    root = Path(__file__).resolve().parents[1]
    env = {"PATH": str(Path(sys.executable).parent) + ":" + "/usr/bin:/bin",
           "PYTHONPATH": str(root)}
    # Use the current interpreter (the venv python when run from it).
    results = {}
    for transport, port, url in (
        ("http", 8765, "http://127.0.0.1:8765/mcp"),
        ("sse", 8766, "http://127.0.0.1:8766/sse"),
    ):
        cmd = [sys.executable, str(root / "mcp_server.py"), "--db", db_path,
               "--transport", transport, "--port", str(port)]
        print(f"starting: {' '.join(cmd)}")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env={**__import__("os").environ, "PYTHONPATH": str(root)})
        try:
            if not _wait_port(port, timeout=25):
                out = proc.stdout.read() if proc.stdout else ""
                raise RuntimeError(f"{transport} server did not open port {port}.\n{out}")
            print(f"{transport}: server listening on port {port}")
            asyncio.run(_check_client(url, transport.upper()))
            results[transport] = "PASSED"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    print(f"\nHTTP: {results.get('http')}, SSE: {results.get('sse')}")
    print("ALL HTTP/SSE LIVE TESTS PASSED")


if __name__ == "__main__":
    run()
