# Launches ULTRON from the local .venv, forwarding all CLI arguments (e.g. --demo, --doctor).
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$MainPy = Join-Path $RepoRoot "main.py"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Virtual environment not found. Run .\install.ps1 first." -ForegroundColor Yellow
    exit 1
}

Push-Location $RepoRoot
try {
    & $VenvPython $MainPy @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
