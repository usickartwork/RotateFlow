@echo off
title RotateFlow
cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
    python main.py
) else (
    echo [ERROR] Virtual environment (.venv) tidak ditemukan!
    echo.
    echo Silakan lakukan setup awal di Command Prompt / PowerShell:
    echo   1. python -m venv .venv
    echo   2. .venv\Scripts\activate
    echo   3. pip install -r requirements.txt
    echo.
    pause
)
