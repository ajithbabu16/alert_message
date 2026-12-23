@echo off
cd /d "%~dp0"
echo =========================================
echo   QuriousBit Slack Alert Runner
echo =========================================
echo   1. Crashes and ANRs (Play Console + Firebase)
echo   2. Freshchat (New chats every 59 min)
echo =========================================
set /p choice="Select option (1 or 2): "

if "%choice%"=="1" (
    .\.venv\Scripts\python.exe main.py
) else if "%choice%"=="2" (
    .\.venv\Scripts\python.exe freshchat_alert.py
) else (
    echo Invalid choice. Please enter 1 or 2.
)
pause
