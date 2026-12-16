@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [Скайнет] Спершу запусти lab.bat один раз.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -e .
echo [Скайнет] Перевіряю всі інструменти, які безпечно запускати (нічого не змінюється)...
".venv\Scripts\python.exe" -m skynet --doctor
pause
