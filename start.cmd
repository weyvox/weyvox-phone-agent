@echo off
rem Starts the program. The first start downloads what it needs into this folder; nothing is installed in the system.
setlocal
title Weyvox Phone Agent
cd /d "%~dp0"
set "UV_UNMANAGED_INSTALL=%~dp0.tools"
set "UV_PYTHON_INSTALL_DIR=%~dp0.tools\python"
set "UV_CACHE_DIR=%~dp0.tools\cache"
set "UV=%~dp0.tools\uv.exe"
if exist "%UV%" goto start
echo The first start takes a few minutes: Python and the libraries are being downloaded.
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/0.13.13/install.ps1 | iex"
if not exist "%UV%" (
  echo The download did not work. Check the internet connection and start again.
  pause
  exit /b 1
)
:start
"%UV%" run --quiet --frozen --no-dev --python 3.12 weyvox-phone-agent %*
if errorlevel 1 pause
