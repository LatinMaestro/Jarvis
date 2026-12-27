@echo off
cd /d "%~dp0"
if not exist .venv (
    py -3 -m venv .venv || goto nopython
)
.venv\Scripts\python -m pip install --quiet --disable-pip-version-check -r requirements.txt || goto failed
.venv\Scripts\python -m jarvis_clipper setup
pause
exit /b

:nopython
echo Python is missing. Install it from https://www.python.org/downloads/ and run this again.
pause
exit /b 1

:failed
echo Could not install what the clipper needs. The error is above.
pause
exit /b 1
