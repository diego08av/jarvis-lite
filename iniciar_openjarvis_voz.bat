@echo off
title OpenJarvis Voz
cd /d "%~dp0"
set PATH=%~dp0.venv\Scripts;%PATH%
echo Iniciando OpenJarvis em Modo Voz (Gemini + Edge TTS)...
"%~dp0.venv\Scripts\jarvis.exe" chat --voice --skip-runtime-panel
pause
