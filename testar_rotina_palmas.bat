@echo off
if not "%~1"=="min" (
  start /min "" "%~f0" min
  exit /b
)
title Testar Rotina J.A.R.V.I.S. (2 Palmas)
cd /d "%~dp0"
echo Executando rotina completa (Spotify + Antigravity + Jarvis na tela secundaria)...
"%~dp0.venv\Scripts\python.exe" "%~dp0jarvis_sentinel.py" --run-now
