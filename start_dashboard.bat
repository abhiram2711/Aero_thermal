@echo off
cd /d "%~dp0"
echo Starting Aero Thermal Edge SAR Console...
start "Aero Thermal HTTP (8085)" cmd /k python -m http.server 8085
start "Aero Thermal AI Fusion (8765)" cmd /k python ai_fusion_server.py
timeout /t 3 /nobreak >nul
start http://localhost:8085
