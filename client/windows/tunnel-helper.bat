@echo off
rem Re-launch as Administrator if needed (the tunnel adapter requires it)
net session >nul 2>&1
if errorlevel 1 (
  if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
  ) else (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0' -ArgumentList '%~1'"
  )
  exit /b
)
title Tunnel helper
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tunnel-helper.ps1" %*
if not "%~1"=="" pause
