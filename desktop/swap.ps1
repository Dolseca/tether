# Finishes a Tether app update. The server unpacks the new version into %LOCALAPPDATA%\Tether\update\new,
# starts this script (from the update folder, not the app folder) and exits. This waits for Tether to close,
# copies the new files over the app folder (your data lives elsewhere and is never touched) and starts it again.
param([int]$ServerPid, [string]$Src, [string]$Dest)
$ErrorActionPreference = 'Continue'
$log = Join-Path $PSScriptRoot 'swap.log'
function Log([string]$m) { Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format s), $m) }

function Our-Processes {
    Get-Process -ErrorAction SilentlyContinue | Where-Object {
        try { $_.Path -and $_.Path.StartsWith($Dest, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
    }
}

# only one swap at a time (the server and Tether.exe may both start this script)
$lock = Join-Path $PSScriptRoot 'swap.lock'
try { $lockFile = [IO.File]::Open($lock, 'OpenOrCreate', 'ReadWrite', 'None') } catch { exit 0 }
if (-not (Test-Path (Join-Path $PSScriptRoot 'swap.pending'))) { $lockFile.Dispose(); exit 0 }   # already done
Log "update: $Src -> $Dest (server $ServerPid)"
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
    $server = Get-Process -Id $ServerPid -ErrorAction SilentlyContinue
    if (-not $server -and -not (Our-Processes)) { break }
    Start-Sleep -Milliseconds 300
}
Our-Processes | ForEach-Object { Log "closing $($_.Name) $($_.Id)"; Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
Get-Process -Id $ServerPid -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 800

robocopy $Src $Dest /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
$rc = $LASTEXITCODE
Log "robocopy exit $rc"
Remove-Item (Join-Path $PSScriptRoot 'swap.pending') -Force -ErrorAction SilentlyContinue
if ($rc -lt 8) { Remove-Item $Src -Recurse -Force -ErrorAction SilentlyContinue }
$lockFile.Dispose()
Remove-Item $lock -Force -ErrorAction SilentlyContinue
Start-Process (Join-Path $Dest 'Tether.exe')
Log "started the new Tether"
