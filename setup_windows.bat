@echo off
title RotateFlow Windows Setup
cd /d "%~dp0"

echo ========================================================
echo        RotateFlow - Setup Otomatis untuk Windows
echo ========================================================
echo.

:: 1. Cek Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python tidak terdeteksi di PATH!
    echo Silakan install Python 3.9 - 3.12 dari https://www.python.org/
    echo Pastikan centang "Add Python to PATH" saat instalasi.
    pause
    exit /b 1
)

:: 2. Cek FFmpeg
ffmpeg -version >nul 2>&1
if %errorlevel% neq 0 (
    echo [PERHATIAN] FFmpeg belum terdeteksi di PATH.
    echo RotateFlow membutuhkan FFmpeg untuk mendeteksi metadata dan rotasi video.
    echo Anda bisa menginstalnya lewat terminal CMD/PowerShell:
    echo    winget install Gyan.FFmpeg
    echo.
)

:: 3. Buat Virtual Environment
if not exist ".venv" (
    echo [1/2] Membuat virtual environment (.venv)...
    python -m venv .venv
) else (
    echo [1/2] Virtual environment (.venv) sudah ada.
)

:: 4. Install Dependencies
echo [2/2] Menginstall dependencies dari requirements.txt...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt

echo.
echo ========================================================
echo Setup selesai!
echo Silakan jalankan RotateFlow dengan mengklik dua kali: run.bat
echo ========================================================
pause
