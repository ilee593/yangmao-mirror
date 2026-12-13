@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts" set "PATH=%~dp0.venv\Scripts;%PATH%"
if not exist "logs" mkdir "logs"
rem App native session sliding renewal: idle 30 min kills it, renew every 15 min.
rem Needs Python 3.12+ (ssl.OP_LEGACY_SERVER_CONNECT); prefers project .venv.
rem No renewable account -> silent exit 0, no failure notification.
python run_all.py --app-keepalive --log "logs\app_keepalive.log" >nul 2>&1
exit /b %errorlevel%
