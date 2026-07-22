@echo off
rem PSP Mod Studio launcher — runs the Hub with your installed Python (needs PySide6).
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 psp_mod_studio.py %*
) else (
    python psp_mod_studio.py %*
)
