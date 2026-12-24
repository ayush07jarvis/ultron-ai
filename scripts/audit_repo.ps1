<#
.SYNOPSIS
    Read-only pre-public security & secret audit for ULTRON.
    Checks tracked files and full git commit history for .env commits,
    user_prefs.json, browser profiles, logs, and leaked secret patterns.
    NEVER modifies git history; prints redacted findings and exits non-zero if any leaks exist.
#>
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Push-Location $RepoRoot

$Findings = 0

function Redact-Line([string]$Line) {
    if (-not $Line) { return "" }
    $r = $Line
    $r = [regex]::Replace($r, 'AIza[0-9A-Za-z\-_]{15,}', 'AIza***REDACTED***')
    $r = [regex]::Replace($r, '\b\d{8,10}:[A-Za-z0-9_-]{35}\b', '***TELEGRAM_TOKEN_REDACTED***')
    $r = [regex]::Replace($r, '((?:IMAP|SMTP)_PASSWORD\s*=\s*)[^\s"''`]+', '$1***REDACTED***')
    $r = [regex]::Replace($r, '[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}', '***@***.***')
    return $r
}

try {
    Write-Host "=== ULTRON Pre-Public Repo & History Secret Audit ===" -ForegroundColor Cyan

    # 1. Check currently tracked sensitive files
    Write-Host "`n[1/3] Checking currently tracked files (git ls-files)..." -ForegroundColor Cyan
    $tracked = & git ls-files
    $badTracked = $tracked | Where-Object {
        ($_ -match '(^|/)\.env(\.|$)' -and $_ -notmatch '\.env\.example$') -or
        $_ -match '(^|/)user_prefs\.json$' -or
        $_ -match 'profiles/whatsapp' -or
        $_ -match '\.log$' -or
        $_ -match '\.db$'
    }
    if ($badTracked) {
        $Findings++
        Write-Host "FAIL: Sensitive file(s) currently tracked in git:" -ForegroundColor Red
        $badTracked | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    } else {
        Write-Host "PASS: No .env, user_prefs.json, browser profile, db, or log files tracked." -ForegroundColor Green
    }

    # 2. Check full git history for committed .env or sensitive files
    Write-Host "`n[2/3] Checking full git commit history for committed .env / logs / prefs..." -ForegroundColor Cyan
    $histFiles = & git log --all --name-only --pretty=format:"COMMIT:%H"
    $curCommit = ""
    $histHits = @()
    foreach ($line in $histFiles) {
        if ($line -like "COMMIT:*") {
            $curCommit = $line.Substring(7, [Math]::Min(8, $line.Length - 7))
            continue
        }
        $f = $line.Trim()
        if (-not $f) { continue }
        if (($f -match '(^|/)\.env(\.|$)' -and $f -notmatch '\.env\.example$') -or
            $f -match '(^|/)user_prefs\.json$' -or
            $f -match '\.log$') {
            $histHits += "$curCommit : $f"
        }
    }
    if ($histHits.Count -gt 0) {
        $Findings++
        Write-Host "FAIL: Sensitive file(s) found in git history:" -ForegroundColor Red
        $histHits | Select-Object -Unique | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    } else {
        Write-Host "PASS: No .env, user_prefs.json, or .log files found in git history." -ForegroundColor Green
    }

    # 3. Scan commit diffs across all history for secret patterns
    Write-Host "`n[3/3] Scanning git history for secret patterns (API keys, app passwords, tokens, personal emails)..." -ForegroundColor Cyan
    $patterns = @(
        @{ Name = "Google/Gemini API Key"; Regex = 'AIza[0-9A-Za-z\-_]{20,}' },
        @{ Name = "16-char IMAP/SMTP Password"; Regex = '(IMAP|SMTP)_PASSWORD=[A-Za-z0-9 ]{16,}' },
        @{ Name = "Telegram Bot Token"; Regex = '\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b' },
        @{ Name = "Personal Gmail/Outlook Address"; Regex = '[A-Za-z0-9._%+\-]+@(gmail|outlook|hotmail|yahoo)\.com' }
    )
    $commits = & git rev-list --all
    $patternHits = @()
    foreach ($p in $patterns) {
        foreach ($c in $commits) {
            $matches = & git grep -n -E $p.Regex $c -- . ':(exclude)scripts/audit_repo.ps1' ':(exclude)tests/*' ':(exclude)README*' ':(exclude)docs/*' 2>$null
            if ($LASTEXITCODE -eq 0 -and $matches) {
                foreach ($m in $matches) {
                    $shortC = $c.Substring(0, [Math]::Min(8, $c.Length))
                    $patternHits += "$($p.Name) @ $shortC : $(Redact-Line $m)"
                }
            }
        }
    }
    if ($patternHits.Count -gt 0) {
        $Findings++
        Write-Host "FAIL: Potential secret/email pattern(s) found in git history:" -ForegroundColor Red
        $patternHits | Select-Object -First 30 | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    } else {
        Write-Host "PASS: No secret patterns or personal email leaks found across git history." -ForegroundColor Green
    }

    Write-Host "`n----------------------------------------------------"
    if ($Findings -gt 0) {
        Write-Host "AUDIT RESULT: FAIL ($Findings check(s) flagged)" -ForegroundColor Red
        exit 1
    }
    Write-Host "AUDIT RESULT: PASS (clean for public GitHub)" -ForegroundColor Green
    exit 0
}
finally {
    Pop-Location
}
