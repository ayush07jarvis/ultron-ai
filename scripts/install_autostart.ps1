# Installs ULTRON silent auto-start for the current Windows user (no admin required).
# Creates a Startup-folder shortcut that launches scripts\launch_ultron.vbs.

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$LauncherVbs = Join-Path $ScriptDir "launch_ultron.vbs"

if (-not (Test-Path $LauncherVbs)) {
  throw "Launcher not found: $LauncherVbs"
}

$StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
if (-not (Test-Path $StartupDir)) {
  New-Item -ItemType Directory -Force -Path $StartupDir | Out-Null
}

$ShortcutPath = Join-Path $StartupDir "ULTRON HUD.lnk"
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = "wscript.exe"
$Shortcut.Arguments = "`"$LauncherVbs`""
$Shortcut.WorkingDirectory = $RepoRoot
$Shortcut.Description = "Launch ULTRON HUD (silent, tray mode)"
$Shortcut.IconLocation = "shell32.dll,220"
$Shortcut.Save()

Write-Host "Installed ULTRON auto-start shortcut:"
Write-Host "  $ShortcutPath"
Write-Host "Target: wscript.exe `"$LauncherVbs`""
