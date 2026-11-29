@echo off
setlocal EnableExtensions
set "ROOT=%~dp0"
cd /d "%ROOT%" || exit /b 2
if not exist "%ROOT%src\main.py" exit /b 2
python "%ROOT%src\main.py" --mode dry-run %*
exit /b %ERRORLEVEL%
