@echo off
title FireGuard AI - Local
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo .venv lama helin. Faylkan waa inuu ku jiraa folder-ka fireguard.
  pause
  exit /b 1
)
echo FireGuard AI - Local
echo Browser-ka ayaa iskiis u furmaya.
echo Si aad u joojiso: Ctrl+C riix, ama daaqaddan xir.
echo.
start "" /b powershell -NoProfile -Command "foreach ($i in 1..60) { try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1', 8000); $c.Close(); Start-Process 'http://127.0.0.1:8000'; break } catch { Start-Sleep 1 } }"
".venv\Scripts\python.exe" run.py
echo.
echo FireGuard wuu istaagay.
pause
