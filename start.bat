@echo off
setlocal
chcp.com 65001 >nul
pushd "%~dp0" || (
  echo [ERROR] Cannot enter script directory.
  pause
  exit /b 1
)

where python.exe >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python.exe not found. Install Python 3.10+ and add it to PATH.
  pause
  popd
  exit /b 1
)

python.exe -c "import flask, requests" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Missing dependencies. Run:
  echo   python.exe -m pip install -r requirements.txt
  pause
  popd
  exit /b 1
)

python.exe app.py
set EXIT_CODE=%ERRORLEVEL%
popd
exit /b %EXIT_CODE%
