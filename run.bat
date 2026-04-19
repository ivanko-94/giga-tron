@echo off
setlocal enabledelayedexpansion
title 3dSky Image Downloader
color 0A

echo.
echo  ============================================
echo   3dSky Model Image Downloader
echo  ============================================
echo.

:: ── 1. Locate Python ─────────────────────────────────────────────────────────
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo  ERROR: Python was not found on this computer.
    echo.
    echo  Please install Python 3.10 or newer from:
    echo    https://www.python.org/downloads/
    echo.
    echo  IMPORTANT: During installation, tick the box that says
    echo    "Add Python to PATH"
    echo.
    goto :fatal
)

for /f "tokens=*" %%v in ('python --version 2^>^&1') do set PY_VER=%%v
echo  Using %PY_VER%
echo.

:: ── 2. Create / reuse virtual environment ───────────────────────────────────
set VENV=%~dp0.venv
if not exist "%VENV%\Scripts\activate.bat" (
    echo  Setting up isolated environment ^(first run only^)...
    python -m venv "%VENV%"
    if %errorlevel% neq 0 (
        echo  ERROR: Could not create virtual environment.
        goto :fatal
    )
    echo  Done.
    echo.
)

call "%VENV%\Scripts\activate.bat"

:: ── 3. Install / upgrade Python packages ────────────────────────────────────
echo  Checking required packages...
pip install --quiet --upgrade -r "%~dp0requirements.txt"
if %errorlevel% neq 0 (
    echo  ERROR: Failed to install required packages.
    goto :fatal
)
echo  Packages OK.
echo.

:: ── 4. Install Playwright browser (Chromium) if needed ──────────────────────
python -c "from playwright.sync_api import sync_playwright; b=sync_playwright().__enter__().chromium.launch(); b.close()" >nul 2>&1
if %errorlevel% neq 0 (
    echo  Installing web browser ^(one-time download, ~150 MB^)...
    echo  This may take a few minutes on a slow connection.
    playwright install chromium
    if %errorlevel% neq 0 (
        echo  ERROR: Could not install the browser.
        goto :fatal
    )
    echo  Browser installed.
    echo.
)

:: ── 5. Run the scraper ───────────────────────────────────────────────────────
echo  Starting download...
echo  ============================================
echo.
python "%~dp0scraper.py"
set EXIT_CODE=%errorlevel%

echo.
if %EXIT_CODE% equ 0 (
    echo  ============================================
    echo   Done! Check the example-directory-structure
    echo   folder for the downloaded .png files.
    echo  ============================================
) else (
    echo  ============================================
    echo   The script finished with errors.
    echo   Check the messages above for details.
    echo  ============================================
)
goto :end

:fatal
echo.
echo  ============================================
echo   Setup failed. Nothing was downloaded.
echo  ============================================

:end
echo.
pause
endlocal
