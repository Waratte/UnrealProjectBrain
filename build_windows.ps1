# Build Windows .exe files for Unreal Project Brain.
# Run on Windows 10/11 with Python 3.12 installed, from the repo root:
#   .\build_windows.ps1
# Produces: dist\UnrealProjectBrain.exe (GUI) and dist\UnrealProjectBrain-MCP.exe (MCP server)
# NOTE: PyInstaller builds for the OS it runs on. Running this on Linux
# would produce Linux binaries, not Windows .exe files.
$ErrorActionPreference = "Stop"

python -m pip install -r requirements.txt

pyinstaller --noconfirm --clean --windowed --name UnrealProjectBrain main_gui.py
pyinstaller --noconfirm --clean --console --name UnrealProjectBrain-MCP mcp_server.py

Write-Host ""
Write-Host "Built:"
Write-Host "  dist\UnrealProjectBrain.exe"
Write-Host "  dist\UnrealProjectBrain-MCP.exe"
