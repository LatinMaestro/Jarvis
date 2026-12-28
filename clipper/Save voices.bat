@echo off
title Jarvis Clips
if not exist "%~dp0app\python\python.exe" (
    echo Unzip the whole Jarvis Clips folder first, then open this again.
    pause
    exit /b 1
)
"%~dp0app\python\python.exe" -E -s "%~dp0app\save_voices.py" %*
echo.
if not defined CI pause
