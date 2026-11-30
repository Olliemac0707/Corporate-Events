@echo off
setlocal
set "TASK_PYTHON=%~dp0..\..\..\..\..\.venv\Scripts\python.exe"
if not exist "%TASK_PYTHON%" (
    echo The project Python environment was not found.
    pause
    exit /b 1
)
echo This runs the same private pilot once with clearer error categories.
echo Enter your WRDS account details only in this window, not in chat.
echo Keep Duo Mobile ready to approve any sign-in request.
"%TASK_PYTHON%" -I -B "%~dp0corporate_events\exploratory_wrds_diagnostics.py"
set "TASK_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %TASK_EXIT%
