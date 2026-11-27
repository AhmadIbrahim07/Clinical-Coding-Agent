@echo off
title AI Clinical Coding & Medication Intelligence Agent
cd /d "%~dp0"

rem The project runs from its own virtual environment (.venv), never the system Python.
if not exist ".venv\Scripts\python.exe" (
    echo Creating the virtual environment in .venv - first run only, takes a few minutes...
    python -m venv .venv || goto :fail
    ".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
    ".venv\Scripts\python.exe" -m spacy download en_core_web_sm || goto :fail
)

echo Starting Clinical Decision Support Server...
".venv\Scripts\python.exe" run.py
pause
exit /b

:fail
echo Setup failed - see the messages above.
pause
exit /b 1
