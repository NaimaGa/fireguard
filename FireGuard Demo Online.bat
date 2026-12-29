@echo off
title FireGuard AI - Demo Online
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo .venv lama helin. Faylkan waa inuu ku jiraa folder-ka fireguard.
  pause
  exit /b 1
)
echo FireGuard AI - Demo Online: muuqaal dab ah oo la duubay, webcam ma shidna.
echo Link-ga telefoonka wuxuu ka soo baxayaa ONLINE.
echo Si aad u joojiso: Ctrl+C riix, ama daaqaddan xir.
echo.
start "" /b powershell -NoProfile -Command "foreach ($i in 1..60) { try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1', 8000); $c.Close(); Start-Process 'http://127.0.0.1:8000'; break } catch { Start-Sleep 1 } }"
".venv\Scripts\python.exe" run.py --online --demo videos\fire\town_hall_fire.webm
echo.
echo FireGuard wuu istaagay.
pause
