@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts" set "PATH=%~dp0.venv\Scripts;%PATH%"
if not exist "logs" mkdir "logs"
rem Check inbox for HAR attachments every 10 minutes and import them.
python mail_watch.py --once --log "logs\mail_watch.log" >nul 2>&1
exit /b %errorlevel%
