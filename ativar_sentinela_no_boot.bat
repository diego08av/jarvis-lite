@echo off
title Ativar J.A.R.V.I.S. Sentinela no Boot do Windows
cd /d "%~dp0"

set "STARTUP_VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\OpenJarvis_Sentinela_Palmas.vbs"

echo Criando inicializacao silenciosa no Windows Startup...
> "%STARTUP_VBS%" echo Set WshShell = CreateObject("WScript.Shell")
>> "%STARTUP_VBS%" echo WshShell.CurrentDirectory = "%~dp0"
>> "%STARTUP_VBS%" echo WshShell.Run """%~dp0.venv\Scripts\pythonw.exe"" ""%~dp0jarvis_sentinel.py""", 0, False

echo Iniciando Sentinela agora em segundo plano...
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0jarvis_sentinel.py"

echo.
echo [OK] Pronto! O Sentinela de 2 Palmas ja esta rodando e vai iniciar automaticamente sem janela preta sempre que voce ligar o Windows.
timeout /t 2 /nobreak >nul
