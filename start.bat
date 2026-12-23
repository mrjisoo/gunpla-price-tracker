@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 找不到 Python 虚拟环境，请按 README.md 安装依赖。
  pause
  exit /b 1
)
start "" powershell.exe -NoProfile -WindowStyle Hidden -Command "$url='http://127.0.0.1:8787'; for ($i=0; $i -lt 60; $i++) { try { $r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri $url; if ($r.StatusCode -eq 200 -and ($r.Content.Contains('/static/app.js') -or $r.Content.Contains('/ui/site.js'))) { Start-Process $url; break } } catch {} Start-Sleep -Milliseconds 500 }"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8787
if errorlevel 1 pause
