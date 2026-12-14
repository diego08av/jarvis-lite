@echo off
if not "%~1"=="min" (
  start /min "" "%~f0" min
  exit /b
)
title OpenJarvis GUI (Mantenha esta janela minimizada)
cd /d "%~dp0"
set PATH=%~dp0.venv\Scripts;%PATH%
set OPENJARVIS_VITE_PROXY_TARGET=http://127.0.0.1:8010

echo Limpando processos antigos nas portas 8010, 5173 e desktop helper...
powershell -NoProfile -WindowStyle Hidden -Command "Get-NetTCPConnection -LocalPort 8010,5173 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*jarvis_desktop_helper*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo Iniciando API do OpenJarvis na porta 8010...
start "OpenJarvis API" /min "%~dp0.venv\Scripts\jarvis.exe" serve --host 127.0.0.1 --port 8010

echo Aguardando API ficar pronta...
powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 40; $i++) { try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"

echo Iniciando OpenJarvis Desktop Helper (overlay + hotkeys globais)...
start "OpenJarvis Desktop Helper" /min "%~dp0.venv\Scripts\pythonw.exe" "%~dp0jarvis_desktop_helper.py" --replace

echo Abrindo navegador em http://127.0.0.1:5173 ...
start "" http://127.0.0.1:5173

echo Iniciando interface grafica (pode deixar minimizada)...
npm.cmd --prefix "%~dp0frontend" run dev -- --host 127.0.0.1 --port 5173 --strictPort
