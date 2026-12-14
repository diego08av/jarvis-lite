@echo off
title OpenJarvis Sentinela de Palmas
cd /d "%~dp0"
echo Limpando instancias anteriores do Sentinela de Palmas...
powershell -NoProfile -NonInteractive -WindowStyle Hidden -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*jarvis_sentinel*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Iniciando Sentinela de 2 Palmas do J.A.R.V.I.S. 2.0 em segundo plano...
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0jarvis_sentinel.py" --replace
echo [OK] Sentinela ativo! Agora, mesmo com tudo fechado, bata 2 palmas para iniciar sua rotina J.A.R.V.I.S. 2.0.
timeout /t 3 /nobreak >nul
