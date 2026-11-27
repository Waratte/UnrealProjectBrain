# Build Windows .exe files for Unreal Project Brain.
# Run on Windows 10/11 with Python 3.12 installed, from the repo root:
#   .\build_windows.ps1
# Produces: dist\UnrealProjectBrain.exe (GUI) and dist\UnrealProjectBrain-MCP.exe (MCP server)
# NOTE: PyInstaller builds for the OS it runs on. Running this on Linux
# would produce Linux binaries, not Windows .exe files.
$ErrorActionPreference = "Stop"

python -m pip install -r requirements.txt

# Restore the binary icon files from their base64 text form
# (assets/icon.png.b64 / icon.ico.b64) if they are not present.
python tools/decode_icon.py

pyinstaller --noconfirm --clean --windowed --name UnrealProjectBrain --icon assets/icon.ico --add-data "assets/icon.png;assets" --add-data "assets/icon.ico;assets" --add-data "assets/icon.png.b64;assets" --add-data "assets/icon.ico.b64;assets" main_gui.py
pyinstaller --noconfirm --clean --console --name UnrealProjectBrain-MCP --icon assets/icon.ico mcp_server.py

Write-Host ""
Write-Host "Built:"
Write-Host "  dist\UnrealProjectBrain.exe"
Write-Host "  dist\UnrealProjectBrain-MCP.exe"
