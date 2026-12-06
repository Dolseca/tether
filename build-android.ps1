# Builds Tether.apk (the phone app) without Gradle or Android Studio.
# Needs a JDK (17 or newer) and the Android SDK "build-tools" and "platforms" packages.
# The version comes from VERSION in pc/server.py: 3.1.2 -> versionName 3.1.2, versionCode 30102.
param(
    [string]$Jdk = "$env:LOCALAPPDATA\Android\jdk",
    [string]$Sdk = "$env:LOCALAPPDATA\Android\Sdk",
    # The signing key. Every future build must use the same key or phones refuse the update, so it lives
    # outside the repo (never commit it) - back this file up.
    [string]$Keystore = "$env:USERPROFILE\.tether\tether-release.keystore"
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

function Assert-Exit([string]$step) {
    if ($LASTEXITCODE -ne 0) { throw "$step failed (exit code $LASTEXITCODE)" }
}

$m = Select-String -Path "$root\pc\server.py" -Pattern 'VERSION = "(\d+)\.(\d+)\.(\d+)"'
if (-not $m) { throw "No VERSION in pc/server.py" }
$g = $m.Matches[0].Groups
$VersionName = "$($g[1].Value).$($g[2].Value).$($g[3].Value)"
$VersionCode = [int]$g[1].Value * 10000 + [int]$g[2].Value * 100 + [int]$g[3].Value

if (-not (Test-Path "$Jdk\bin\javac.exe")) { throw "No JDK found at $Jdk" }
$buildTools = Get-ChildItem "$Sdk\build-tools" -Directory | Sort-Object { [version]($_.Name -replace '[^0-9.]', '') } | Select-Object -Last 1
$platform = Get-ChildItem "$Sdk\platforms" -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'android.jar') } |
    Sort-Object { [double]($_.Name -replace '[^0-9.]', '') } | Select-Object -Last 1
if (-not $buildTools -or -not $platform) { throw "Android SDK build-tools or platform missing under $Sdk" }
$bt = $buildTools.FullName
$androidJar = Join-Path $platform.FullName 'android.jar'

$env:JAVA_HOME = $Jdk
$env:PATH = "$Jdk\bin;$env:PATH"

$out = Join-Path $root 'build\android'
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Force "$out\gen", "$out\classes", "$out\dex" | Out-Null
Write-Host "Building Tether $VersionName ($VersionCode) for Android with $($buildTools.Name) / $($platform.Name)"

Write-Host "1/6 Compiling resources"
& "$bt\aapt2.exe" compile --dir "$root\android\res" -o "$out\res.zip"
Assert-Exit 'aapt2 compile'
& "$bt\aapt2.exe" link -o "$out\base.apk" -I $androidJar --manifest "$root\android\AndroidManifest.xml" -A "$root\android\assets" `
    --java "$out\gen" --min-sdk-version 31 --target-sdk-version 35 --version-code $VersionCode --version-name $VersionName "$out\res.zip"
Assert-Exit 'aapt2 link'

Write-Host "2/6 Compiling Java"
$sources = @(Get-ChildItem "$root\android\src", "$out\gen" -Recurse -Filter *.java | ForEach-Object { $_.FullName })
& "$Jdk\bin\javac.exe" -nowarn -Xlint:-options -source 11 -target 11 -encoding UTF-8 -classpath $androidJar -d "$out\classes" $sources
Assert-Exit 'javac'
& "$Jdk\bin\jar.exe" --create --file "$out\classes.jar" -C "$out\classes" .
Assert-Exit 'jar'

Write-Host "3/6 Converting to dex"
& "$bt\d8.bat" --release --min-api 31 --lib $androidJar --output "$out\dex" "$out\classes.jar"
Assert-Exit 'd8'

Write-Host "4/6 Packaging"
Copy-Item "$out\base.apk" "$out\unsigned.apk"
& "$Jdk\bin\jar.exe" --update --file "$out\unsigned.apk" -C "$out\dex" classes.dex
Assert-Exit 'add classes.dex'
& "$bt\zipalign.exe" -f -p 4 "$out\unsigned.apk" "$out\aligned.apk"
Assert-Exit 'zipalign'

Write-Host "5/6 Signing"
if (-not (Test-Path $Keystore)) {
    New-Item -ItemType Directory -Force (Split-Path $Keystore) | Out-Null
    & "$Jdk\bin\keytool.exe" -genkeypair -keystore $Keystore -storetype PKCS12 -alias tether -keyalg RSA -keysize 2048 `
        -validity 20000 -storepass tether-local -keypass tether-local -dname "CN=Tether"
    Assert-Exit 'keytool'
    Write-Host "  New signing key: $Keystore  (back it up: without it, phones can't take updates)" -ForegroundColor Yellow
}
New-Item -ItemType Directory -Force "$root\dist" | Out-Null
$apk = Join-Path $root 'dist\Tether.apk'
& "$bt\apksigner.bat" sign --ks $Keystore --ks-key-alias tether --ks-pass pass:tether-local --key-pass pass:tether-local --out $apk "$out\aligned.apk"
Assert-Exit 'apksigner sign'

Write-Host "6/6 Verifying"
& "$bt\apksigner.bat" verify $apk
Assert-Exit 'apksigner verify'
Remove-Item "$apk.idsig" -ErrorAction SilentlyContinue
Write-Host "Built $apk"
