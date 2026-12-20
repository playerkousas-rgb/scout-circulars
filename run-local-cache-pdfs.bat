@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
REM Track2: fetch pending PDFs from this machine (clean IP) into the
REM Supabase cache the publish workflow reads first. See
REM tools/cache_pdf_local.py docstring.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
python tools/cache_pdf_local.py
echo.
echo If no errors above, next step: run ig-pdf-story workflow with publish ticked.
pause
exit /b %errorlevel%
