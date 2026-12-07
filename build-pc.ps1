# Builds Tether for Windows: dist\Tether\ (the app folder), dist\Tether-PC.zip (what a release ships) and
# dist\Tether-Voice.zip (the on-PC speech engine, downloaded by the app once, the first time it's needed).
# The app carries its own Python (the official embeddable build) with Tether's packages, so the PC it runs
# on needs nothing installed. Tether.exe is compiled with the C# compiler that ships with Windows.
# Needs: Python 3.12 on this PC (to fetch the packages with pip) and internet the first time.
param(
    [string]$PythonVersion = "3.12.10",
    [string]$Python = "python"
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$d = Join-Path $root 'desktop'
$cache = Join-Path $root 'build\cache'
$out = Join-Path $root 'dist\Tether'
$zip = Join-Path $root 'dist\Tether-PC.zip'
$fw = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $fw 'csc.exe'
if (-not (Test-Path $csc)) { throw "The .NET Framework C# compiler was not found at $csc" }

$m = Select-String -Path "$root\pc\server.py" -Pattern 'VERSION = "(\d+\.\d+\.\d+)"'
$Version = $m.Matches[0].Groups[1].Value
Write-Host "Building Tether $Version for Windows"

if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Force $out, $cache, (Join-Path $root 'build\pc') | Out-Null

Write-Host '1/6 Python'
$pyZip = Join-Path $cache "python-$PythonVersion-embed-amd64.zip"
if (-not (Test-Path $pyZip)) {
    $url = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
    Write-Host "  downloading $url"
    Invoke-WebRequest -Uri $url -OutFile "$pyZip.part" -UseBasicParsing
    Move-Item "$pyZip.part" $pyZip -Force
}
Expand-Archive -Path $pyZip -DestinationPath "$out\python" -Force
# let the embedded Python load site-packages (and its .pth files, which pywin32 needs)
$pth = Get-ChildItem "$out\python" -Filter 'python*._pth' | Select-Object -First 1
$lines = (Get-Content $pth.FullName) -replace '^#\s*import site', 'import site'
# a ._pth file also stops Python adding the script's folder to the path, so name Tether's code folder here
if (-not ($lines -contains 'Lib\site-packages')) { $lines = @($lines[0..($lines.Count - 2)]) + 'Lib\site-packages' + '..\app\pc' + $lines[-1] }
Set-Content -Path $pth.FullName -Value $lines -Encoding ASCII

Write-Host '2/6 Packages'
$site = Join-Path $out 'python\Lib\site-packages'
New-Item -ItemType Directory -Force $site | Out-Null
$short = ($PythonVersion -split '\.')[0..1] -join ''
& $Python -m pip install --disable-pip-version-check --no-warn-script-location -q --upgrade --target $site `
    --platform win_amd64 --python-version $short --implementation cp --only-binary=:all: `
    -r (Join-Path $root 'pc\requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
Get-ChildItem $site -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
Remove-Item (Join-Path $site 'bin') -Recurse -Force -ErrorAction SilentlyContinue

Write-Host '3/6 App files'
foreach ($dir in 'pc', 'web', 'hooks') {
    robocopy (Join-Path $root $dir) (Join-Path $out "app\$dir") /E /XD data __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copy $dir failed" }
}
Copy-Item (Join-Path $root 'README.md'), (Join-Path $d 'swap.ps1'), (Join-Path $d 'install.ps1'), (Join-Path $d 'Install Tether.cmd') $out
if (Test-Path (Join-Path $root 'LICENSE')) { Copy-Item (Join-Path $root 'LICENSE') $out }

Write-Host '4/6 Tether.exe'
$gen = Join-Path $root 'build\pc\Program.gen.cs'
(Get-Content (Join-Path $d 'src\Program.cs') -Raw -Encoding UTF8).Replace('__VERSION__', $Version) | Set-Content $gen -Encoding UTF8
$refs = @(
    "/r:$d\lib\Microsoft.Web.WebView2.Core.dll", "/r:$d\lib\Microsoft.Web.WebView2.WinForms.dll",
    '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll', "/r:$fw\System.Web.Extensions.dll"
)
& $csc /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$out\Tether.exe" "/win32icon:$d\tether.ico" "/win32manifest:$d\app.manifest" @refs $gen
if ($LASTEXITCODE -ne 0) { throw 'compile failed' }
Copy-Item "$d\lib\Microsoft.Web.WebView2.Core.dll", "$d\lib\Microsoft.Web.WebView2.WinForms.dll", "$d\lib\WebView2Loader.dll" $out

Write-Host '5/6 Packing'
if (Test-Path $zip) { Remove-Item $zip -Force }
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
# entries are written one by one so their paths use '/', which every unzip tool understands
$archive = [IO.Compression.ZipFile]::Open($zip, 'Create')
try {
    Get-ChildItem $out -Recurse -File | ForEach-Object {
        $name = $_.FullName.Substring($out.Length + 1).Replace('\', '/')
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $_.FullName, $name, 'Optimal')
    }
} finally { $archive.Dispose() }
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Built $out and $zip ($mb MB)"

Write-Host '6/6 Voice pack'
# Rebuilt only when requirements-voice.txt or the pack id in listen.py changes.
$voiceReq = Join-Path $root 'pc\requirements-voice.txt'
$packId = (Select-String -Path "$root\pc\listen.py" -Pattern 'PACK_ID = "(\w+)"').Matches[0].Groups[1].Value
$hash = (Get-FileHash $voiceReq -Algorithm SHA256).Hash.Substring(0, 12)
$voiceCache = Join-Path $cache "voice-$packId-$hash.zip"
$voiceZip = Join-Path $root 'dist\Tether-Voice.zip'
if (-not (Test-Path $voiceCache)) {
    $vdir = Join-Path $root 'build\voice'
    if (Test-Path $vdir) { Remove-Item $vdir -Recurse -Force }
    $vsite = Join-Path $vdir 'site-packages'
    New-Item -ItemType Directory -Force $vsite | Out-Null
    & $Python -m pip install --disable-pip-version-check --no-warn-script-location -q --target $vsite `
        --platform win_amd64 --python-version $short --implementation cp --only-binary=:all: -r $voiceReq
    if ($LASTEXITCODE -ne 0) { throw 'pip install (voice) failed' }
    Get-ChildItem $vsite -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
    Remove-Item (Join-Path $vsite 'bin') -Recurse -Force -ErrorAction SilentlyContinue
    $archive = [IO.Compression.ZipFile]::Open("$voiceCache.part", 'Create')
    try {
        Get-ChildItem $vdir -Recurse -File | ForEach-Object {
            $name = $_.FullName.Substring($vdir.Length + 1).Replace('\', '/')
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $_.FullName, $name, 'Optimal')
        }
    } finally { $archive.Dispose() }
    Move-Item "$voiceCache.part" $voiceCache -Force
}
Copy-Item $voiceCache $voiceZip -Force
$vmb = [math]::Round((Get-Item $voiceZip).Length / 1MB, 1)
Write-Host "Built $voiceZip ($vmb MB)"
