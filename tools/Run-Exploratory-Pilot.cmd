@echo off
setlocal
set "TASK_PYTHON=%~dp0..\..\..\..\..\.venv\Scripts\python.exe"
if not exist "%TASK_PYTHON%" (
    echo The project Python environment was not found.
    pause
    exit /b 1
)
echo This pilot writes a private report on this computer.
echo Enter your account details only in this window, not in chat.
"%TASK_PYTHON%" -I -B "%~dp0corporate_events\exploratory_wrds_local.py" --run-local
set "TASK_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %TASK_EXIT%
