@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1

py -3 -c "import sys, PySide6.QtWidgets; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto run_py

python -c "import sys, PySide6.QtWidgets; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto run_python

echo Python 3.10 이상과 PySide6를 설치한 뒤 다시 실행해 주세요.
echo PowerShell에서 python --version으로 확인하고 python -m pip install PySide6-Essentials로 설치할 수 있습니다.
pause
exit /b 1

:run_py
py -3 "%~dp0ai_cli_monitor.py" %*
goto done

:run_python
python "%~dp0ai_cli_monitor.py" %*

:done
set "app_exit=%errorlevel%"
if not "%app_exit%"=="0" pause
exit /b %app_exit%
