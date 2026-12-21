@echo off
rem ProxMenux - prepares this Windows installation as a Proxmox VE template.
rem It asks for administrator rights and runs prepare-template.ps1 from this disc.
net session >nul 2>&1
if errorlevel 1 (
    powershell.exe -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0prepare-template.ps1"
if errorlevel 1 pause
