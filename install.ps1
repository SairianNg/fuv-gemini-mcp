# Install fuv-gemini for ONE person (you), on your own computer. See README.md.
# Usage: install.ps1 [path\to\fuv-settings.json]
param([string]$SettingsFile = "fuv-settings.json")
$ErrorActionPreference = "Stop"
$NeedFile = @'
You need a private file, fuv-settings.json. It tells Google where FUV signs in (the workforce pool and provider)
and which Gemini to use. The Gemini Enterprise link cannot replace it. Ask an FUV student who already uses
fuv-gemini to run "fuv-gemini setup --share" and send you the file.
'@
if ($SettingsFile -match '^https?://') {
    Write-Host "This is a link, not a file: $SettingsFile"
    Write-Host $NeedFile
    exit 1
}
if ($PSBoundParameters.ContainsKey("SettingsFile") -and -not (Test-Path $SettingsFile)) {
    Write-Host "No such file: $SettingsFile"
    Write-Host $NeedFile
    exit 1
}
if (Test-Path $SettingsFile) { $SettingsFile = (Resolve-Path $SettingsFile).Path }   # before moving to the repo folder
Set-Location $PSScriptRoot
$PW_VERSION = "1.62.1"

$pyCmd = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    try {
        & py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $pyCmd = "py -3" }
    } catch {}
}
if (-not $pyCmd -and (Get-Command python -ErrorAction SilentlyContinue)) {
    try {
        & python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $pyCmd = "python" }
    } catch {}
}
if (-not $pyCmd) {
    Write-Host "Needs Python 3.9+"
    exit 1
}
if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) {
    Write-Host "Needs the Google Cloud CLI (gcloud): https://cloud.google.com/sdk/docs/install"
    exit 1
}

$DataDir = Join-Path $env:LOCALAPPDATA "fuv-gemini"
$BinDir = Join-Path $DataDir "bin"
$NotesDir = Join-Path $DataDir "notes"
$GcloudDir = if ($env:CLOUDSDK_CONFIG) { $env:CLOUDSDK_CONFIG } else { Join-Path $env:APPDATA "gcloud" }

New-Item -ItemType Directory -Force -Path $BinDir, $NotesDir, $GcloudDir | Out-Null

# Put fuv_gemini directly under $DataDir (next to bin\) so bin/fuv-gemini finds it via here/..
$PkgDst = Join-Path $DataDir "fuv_gemini"
if (Test-Path $PkgDst) { Remove-Item -Recurse -Force $PkgDst }
Copy-Item -Recurse -Force "fuv_gemini" $PkgDst
Get-ChildItem -Path $PkgDst -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Copy-Item -Force "bin\fuv-gemini" (Join-Path $BinDir "fuv-gemini")
$Launcher = Join-Path $BinDir "fuv-gemini.cmd"
Set-Content -Path $Launcher -Encoding Ascii -Value "@$pyCmd `"%LOCALAPPDATA%\fuv-gemini\bin\fuv-gemini`" %*"
Copy-Item -Force "check-page.js" (Join-Path $DataDir "check-page.js")

Write-Host "installed: $Launcher"

# Page checks (optional): Node 18+ and Playwright's Chromium.
if ((Get-Command node -ErrorAction SilentlyContinue) -and ($env:SKIP_PAGE_CHECKS -ne "1")) {
    Push-Location $DataDir
    try {
        $ok = $true
        if (-not (Test-Path "package.json")) {
            & npm init -y *> $null
            if ($LASTEXITCODE -ne 0) { $ok = $false }
        }
        if ($ok) {
            & npm install --silent "playwright@$PW_VERSION"
            if ($LASTEXITCODE -ne 0) { $ok = $false }
        }
        if ($ok) {
            & npx --yes "playwright@$PW_VERSION" install chromium
            if ($LASTEXITCODE -ne 0) { $ok = $false }
        }
        if ($ok) {
            Write-Host "page checks: on"
        } else {
            Write-Host "page checks: Playwright install failed (jobs still work, checks off)"
        }
    } catch {
        Write-Host "page checks: Playwright install failed (jobs still work, checks off)"
    } finally {
        Pop-Location
    }
} else {
    Write-Host "page checks: off (no node found; install Node 18+ and rerun to turn them on)"
}

# FUV's ids are not in the repo: they come from the privately shared fuv-settings.json.
$Saved = Join-Path $DataDir "settings.json"
if (Test-Path $SettingsFile) {
    & $Launcher setup $SettingsFile
    if ($LASTEXITCODE -ne 0) { exit 1 }
} elseif ((Test-Path $Saved) -and (Select-String -Quiet -SimpleMatch '"project"' $Saved) -and
          (Test-Path (Join-Path $GcloudDir "fuv-wif-login.json"))) {
    Write-Host "FUV settings: already saved"
} else {
    Write-Host "`nNOT READY: the program is installed, but it cannot sign in or reach Gemini yet."
    Write-Host $NeedFile
    Write-Host "Then run: powershell -ExecutionPolicy Bypass -File install.ps1 path\to\fuv-settings.json"
    exit 1
}

$pathEntries = ($env:PATH -split ';') | ForEach-Object { $_.TrimEnd('\') }
if ($pathEntries -notcontains $BinDir.TrimEnd('\')) {
    Write-Host "Add $BinDir to your PATH."
}

Write-Host @'

Next:
  1. Sign in with YOUR FUV account:
       gcloud auth login --login-config="$env:APPDATA\gcloud\fuv-wif-login.json"
  2. Test:   fuv-gemini "say hi in five words"
  3. Add to Claude Code:
       claude mcp add --scope user fuv-gemini -- "$env:LOCALAPPDATA\fuv-gemini\bin\fuv-gemini.cmd" --mcp
'@
