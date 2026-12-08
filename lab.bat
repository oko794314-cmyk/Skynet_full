@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [Скайнет] Перший запуск: створюю середовище і ставлю залежності, це 1-3 хвилини...
  py -3 -m venv .venv 2>nul || python -m venv .venv
  if not exist ".venv\Scripts\python.exe" (
    echo [Скайнет] Не знайшов Python. Постав Python 3.11+ з python.org ^(галочка "Add to PATH"^) і запусти ще раз.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install -q -U pip
  ".venv\Scripts\python.exe" -m pip install -q -e .
)
echo [Скайнет] Запускаю Лаб: http://127.0.0.1:8777
".venv\Scripts\python.exe" -m skynet
pause
