# Runs the API and the web client on this laptop, connected to the real Mavic Mini through the bridge app.
#
# The hosted API on Railway can't reach the phone on the local Wi-Fi, so for real flights both run here.
# Run from the repo root:  powershell -ExecutionPolicy Bypass -File .\run-drone.ps1
#
# Before running: phone plugged into the RC, bridge app open, laptop on the same private Wi-Fi or hotspot.

$root = $PSScriptRoot
Set-Location $root

$bridge = Read-Host "Bridge URL from the phone screen (e.g. http://192.168.1.42:8765)"
$bridge = $bridge.Trim().TrimEnd("/")
if ($bridge -notmatch "^http://") { Write-Host "The URL should start with http://"; exit 1 }

Write-Host "Checking the bridge..."
try {
    $t = Invoke-RestMethod -Uri "$bridge/v1/telemetry" -TimeoutSec 3
    Write-Host ("  link_ok={0} battery={1}% flying={2}" -f $t.link_ok, $t.battery_pct, $t.flying) -ForegroundColor Green
    if (-not $t.link_ok) { Write-Host "  The bridge answers but the drone isn't connected yet. Power it on and plug the phone into the RC." -ForegroundColor Yellow }
} catch {
    Write-Host "  Can't reach $bridge. Check the URL and that the laptop and phone are on the same Wi-Fi." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path ".venv")) {
    Write-Host "Creating the virtual environment (first run only)..."
    py -3.13 -m venv .venv
    if ($LASTEXITCODE -ne 0) { Write-Host "Python 3.13 is needed. Install it from python.org and try again."; exit 1 }
    .\.venv\Scripts\python.exe -m pip install -r api\requirements.txt
}
if (-not (Test-Path "api\models\yolov10n\onnx\model.onnx")) {
    Push-Location api
    ..\.venv\Scripts\python.exe scripts\download_model.py
    Pop-Location
}

Write-Host "Starting the API on http://localhost:8000 (real drone)..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\api'; `$env:COOKIE_SECURE='false'; `$env:DRONE='mini2'; `$env:BRIDGE_URL='$bridge'; ..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000"

Write-Host "Starting the web client on http://localhost:5173 ..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\web'; ..\.venv\Scripts\python.exe -m http.server 5173"

Start-Sleep -Seconds 5
Start-Process "http://localhost:5173/drone.html"
Write-Host ""
Write-Host "Log in, then use the Drone page. The safety pilot keeps the remote controller in hand the whole time." -ForegroundColor Yellow
