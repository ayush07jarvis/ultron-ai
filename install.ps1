<#
.SYNOPSIS
    One-command Windows installer for ULTRON using Astral uv.
.PARAMETER Demo
    Launch ULTRON in safe --demo mode after installation.
.PARAMETER NoShortcut
    Skip creating the Windows Desktop shortcut (ULTRON.lnk).
.PARAMETER SkipLaunch
    Complete setup and doctor check without launching ULTRON.
#>
param(
    [switch]$Demo,
    [switch]$NoShortcut,
    [switch]$SkipLaunch
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

function Refresh-SessionPath {
    $candidates = @(
        (Join-Path $env:USERPROFILE ".local\bin"),
        (Join-Path $env:USERPROFILE ".cargo\bin"),
        [System.Environment]::GetEnvironmentVariable("Path", "Machine"),
        [System.Environment]::GetEnvironmentVariable("Path", "User")
    )
    $parts = ($env:Path -split ";") + ($candidates -join ";" -split ";") |
        Where-Object { $_ -and $_.Trim() -ne "" } |
        Select-Object -Unique
    $env:Path = $parts -join ";"
}

Write-Host "=== ULTRON Windows Installer ===" -ForegroundColor Cyan

# 1. Ensure uv is installed
Refresh-SessionPath
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[1/4] Installing uv..." -ForegroundColor Yellow
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    Refresh-SessionPath
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv installation completed, but 'uv' was not found on PATH."
    }
} else {
    Write-Host "[1/4] uv found: $(uv --version)" -ForegroundColor Green
}

# 2. Install pinned Python version
$PinnedPython = "3.12.10"
$PyVersionFile = Join-Path $RepoRoot ".python-version"
if (Test-Path $PyVersionFile) {
    $rawVer = (Get-Content $PyVersionFile -Raw).Trim()
    if ($rawVer) { $PinnedPython = $rawVer }
}
Write-Host "[2/4] Ensuring Python $PinnedPython via uv..." -ForegroundColor Cyan
& uv python install $PinnedPython

# 3. Create/sync .venv and install dependencies
Write-Host "[3/4] Syncing dependencies into .venv..." -ForegroundColor Cyan
$PyProject = Join-Path $RepoRoot "pyproject.toml"
$UseSync = $false
if (Test-Path $PyProject) {
    $tomlText = Get-Content $PyProject -Raw
    if ($tomlText -match "\[project\]" -or $tomlText -match "\[tool\.uv\]") {
        $UseSync = $true
    }
}

if ($UseSync) {
    & uv sync --python $PinnedPython
} else {
    & uv venv (Join-Path $RepoRoot ".venv") --python $PinnedPython --allow-existing
    & uv pip install --python (Join-Path $RepoRoot ".venv\Scripts\python.exe") -r (Join-Path $RepoRoot "requirements.txt")
}

# 4. Desktop shortcut (unless -NoShortcut)
$RunPs1 = Join-Path $RepoRoot "run.ps1"
if (-not $NoShortcut) {
    try {
        $DesktopDir = [Environment]::GetFolderPath("Desktop")
        if ($DesktopDir) {
            $ShortcutPath = Join-Path $DesktopDir "ULTRON.lnk"
            $WshShell = New-Object -ComObject WScript.Shell
            $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
            $Shortcut.TargetPath = "powershell.exe"
            $Shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$RunPs1`""
            $Shortcut.WorkingDirectory = $RepoRoot
            $Shortcut.Description = "Launch ULTRON AI Desktop Assistant"
            $Shortcut.IconLocation = "shell32.dll,220"
            $Shortcut.Save()
            Write-Host "[4/4] Desktop shortcut created: $ShortcutPath" -ForegroundColor Green
        }
    } catch {
        Write-Warning "Could not create desktop shortcut: $_"
    }
} else {
    Write-Host "[4/4] Skipping desktop shortcut (-NoShortcut)." -ForegroundColor DarkGray
}

# 5. Run diagnostics
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
Write-Host "`nRunning ULTRON system doctor..." -ForegroundColor Cyan
try {
    & $VenvPython (Join-Path $RepoRoot "main.py") --doctor
} catch {
    Write-Warning "Doctor check exited with warnings: $_"
}

# 6. Optional launch
if (-not $SkipLaunch) {
    $launchArgs = @()
    if ($Demo) { $launchArgs += "--demo" }
    Write-Host "`nLaunching ULTRON $($launchArgs -join ' ')..." -ForegroundColor Green
    & $RunPs1 @launchArgs
} else {
    Write-Host "`nInstall complete. Run .\run.ps1 (or .\run.ps1 --demo) to start ULTRON." -ForegroundColor Green
}
