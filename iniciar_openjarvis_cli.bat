@echo off
title OpenJarvis CLI
cd /d "%~dp0"
set PATH=%~dp0.venv\Scripts;%PATH%
echo Iniciando OpenJarvis CLI...
"%~dp0.venv\Scripts\jarvis.exe"
pause
