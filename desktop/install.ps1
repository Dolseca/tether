# Installs Tether for Windows for the current user (no admin rights needed):
# copies the app to %LOCALAPPDATA%\Programs\Tether, adds Start menu and desktop shortcuts,
# turns on "start with Windows", connects Claude Code's alerts, then starts Tether.
# Your settings, pairing and memory live in %LOCALAPPDATA%\Tether\data and are kept across installs.
# Run:  powershell -ExecutionPolicy Bypass -File install.ps1  [-ImportFrom <old pc\data folder>] [-NoStartup] [-NoHooks]
param([string]$ImportFrom = "", [switch]$NoStartup, [switch]$NoHooks)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
if (-not (Test-Path (Join-Path $src 'Tether.exe'))) { throw "Tether.exe not found next to this script. Unzip Tether-PC.zip first." }
$dest = Join-Path $env:LOCALAPPDATA 'Programs\Tether'
$data = Join-Path $env:LOCALAPPDATA 'Tether\data'

Write-Host "Installing Tether to $dest"
# close a running copy (the app, then its server) so its files can be replaced
Get-Process -ErrorAction SilentlyContinue | Where-Object {
    try { $_.Path -and $_.Path.StartsWith($dest, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
} | ForEach-Object { $_.CloseMainWindow() | Out-Null; Start-Sleep -Milliseconds 600; if (-not $_.HasExited) { Stop-Process -Id $_.Id -Force } }

if ([IO.Path]::GetFullPath($src).TrimEnd('\') -ne [IO.Path]::GetFullPath($dest).TrimEnd('\')) {
    New-Item -ItemType Directory -Force $dest | Out-Null
    robocopy $src $dest /MIR /XF install.ps1 "Install Tether.cmd" /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy failed (robocopy $LASTEXITCODE)" }
}

# bring over settings, pairing and memory from a copy that ran from source (e.g. C:\Tether\pc\data)
if ($ImportFrom -and (Test-Path (Join-Path $ImportFrom 'config.json')) -and -not (Test-Path (Join-Path $data 'config.json'))) {
    New-Item -ItemType Directory -Force $data | Out-Null
    robocopy $ImportFrom $data /E /NFL /NDL /NJH /NJS /NP | Out-Null
    Write-Host "Imported your settings and pairing from $ImportFrom"
}

$exe = Join-Path $dest 'Tether.exe'
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in [Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop')) {
    $lnk = $shell.CreateShortcut((Join-Path $dir 'Tether.lnk'))
    $lnk.TargetPath = $exe
    $lnk.WorkingDirectory = $dest
    $lnk.IconLocation = "$exe,0"
    $lnk.Description = 'Tether: Nova, your PC from your phone, clipboard sync and Claude alerts'
    $lnk.Save()
}
if (-not $NoStartup) {
    Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'Tether' -Value "`"$exe`" --hidden"
}
if (-not $NoHooks -and (Test-Path (Join-Path $env:USERPROFILE '.claude'))) {
    $env:TETHER_DATA = $data
    & (Join-Path $dest 'python\python.exe') (Join-Path $dest 'app\hooks\install_hooks.py')
    if ($LASTEXITCODE -eq 0) { Write-Host "Claude Code will now tell Tether when it finishes or needs you." }
}

Start-Process $exe
Write-Host ""
Write-Host "Done. Tether is starting (look for its icon in the tray). Find it later in the Start menu as Tether." -ForegroundColor Green
