# Tether setup for Windows. Run from the tether folder:
#   powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$pc = Join-Path $root "pc"

Write-Host "`n== Tether setup ==`n" -ForegroundColor Cyan

# 1. Python
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { Write-Host "Python 3.10+ is needed: https://www.python.org/downloads/ (tick 'Add to PATH')" -ForegroundColor Red; exit 1 }
& python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if ($LASTEXITCODE -ne 0) { Write-Host "Python 3.10 or newer is needed." -ForegroundColor Red; exit 1 }

# 2. Packages
Write-Host "Installing Python packages..."
& python -m pip install --quiet --upgrade -r (Join-Path $pc "requirements.txt")

# 3. Config (creates pc\data\config.json with a fresh secret token)
Push-Location $pc
& python -c "import config; c = config.load(); print('Config ready: ' + str(config.CONFIG_PATH))"
Pop-Location

# 4. Claude Code hooks
$a = Read-Host "Add Claude Code alerts (finished / needs you / approve from phone)? [Y/n]"
if ($a -ne "n") { & python (Join-Path $root "hooks\install_hooks.py") }

# 5. Firewall (lets the phone reach the PC on your home Wi-Fi; private networks only)
$a = Read-Host "Allow Tether through Windows Firewall on private networks (asks for admin)? [Y/n]"
if ($a -ne "n") {
  $port = (Get-Content (Join-Path $pc "data\config.json") | ConvertFrom-Json).port
  $cmd = "Remove-NetFirewallRule -DisplayName 'Tether' -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName 'Tether' -Direction Inbound -Protocol TCP -LocalPort $port -Action Allow -Profile Private | Out-Null"
  Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile", "-Command", $cmd
  Write-Host "Firewall rule added for port $port (private networks)."
  Write-Host "If your Wi-Fi is set to 'Public' in Windows, switch it to 'Private' in Settings > Network." -ForegroundColor Yellow
}

# 6. Start with Windows
$a = Read-Host "Start Tether automatically when you sign in to Windows? [Y/n]"
if ($a -ne "n") {
  $pyw = Join-Path (Split-Path $py) "pythonw.exe"
  if (-not (Test-Path $pyw)) { $pyw = $py }
  $lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Tether.lnk"
  $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
  $s.TargetPath = $pyw
  $s.Arguments = "`"$(Join-Path $pc 'server.py')`""
  $s.WorkingDirectory = $pc
  $s.Description = "Tether PC server"
  $s.Save()
  Write-Host "Added to Startup: $lnk"
}

Write-Host "`nDone. Start Tether now with start-tether.bat, then scan the QR code with your phone.`n" -ForegroundColor Green
