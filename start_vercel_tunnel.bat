@echo off
cd /d "%~dp0"
echo Starting Aero Thermal Edge Backend (Port 8765 - HTTP + WebSocket)...
start "Aero Thermal Server (8765)" cmd /k python ai_fusion_server.py
echo.
echo Starting Cloudflare Tunnel for Vercel Dashboard...
echo Copy the https://*.trycloudflare.com URL and paste it into your Vercel dashboard!
if exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" (
  "C:\Program Files (x86)\cloudflared\cloudflared.exe" tunnel --url http://localhost:8765
) else (
  cloudflared tunnel --url http://localhost:8765
)
