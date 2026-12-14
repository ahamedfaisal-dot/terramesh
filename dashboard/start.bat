@echo off
rem TeraMesh dashboard. Extra options pass through, e.g.  start.bat --port COM12   or   start.bat --demo
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    python -m venv .venv || goto :nopython
    .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :eof
)
start "" http://localhost:8765
.venv\Scripts\python.exe server.py %*
goto :eof
:nopython
echo Python was not found. Install Python 3.9 or newer and tick "Add to PATH".
pause
