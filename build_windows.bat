@echo off
REM Build Windows .exe files for Unreal Project Brain.
REM Run on Windows 10/11 with Python 3.12 installed. Run from the repo root.
REM Produces: dist\UnrealProjectBrain.exe (GUI) and dist\UnrealProjectBrain-MCP.exe (MCP server)
REM NOTE: PyInstaller builds for the OS it runs on. Running this on Linux
REM would produce Linux binaries, not Windows .exe files.

python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

REM Restore the binary icon files from their base64 text form
REM (assets/icon.png.b64 / icon.ico.b64) if they are not present.
python tools\decode_icon.py
if errorlevel 1 exit /b 1

pyinstaller --noconfirm --clean --windowed --name UnrealProjectBrain --icon assets/icon.ico --add-data "assets/icon.png;assets" --add-data "assets/icon.ico;assets" --add-data "assets/icon.png.b64;assets" --add-data "assets/icon.ico.b64;assets" main_gui.py
if errorlevel 1 exit /b 1

pyinstaller --noconfirm --clean --console --name UnrealProjectBrain-MCP --icon assets/icon.ico mcp_server.py
if errorlevel 1 exit /b 1

echo.
echo Built:
echo   dist\UnrealProjectBrain.exe
echo   dist\UnrealProjectBrain-MCP.exe
