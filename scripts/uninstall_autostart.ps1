# Removes ULTRON silent auto-start shortcut for the current Windows user.

$ErrorActionPreference = "Stop"

$StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
$ShortcutPath = Join-Path $StartupDir "ULTRON HUD.lnk"

if (Test-Path $ShortcutPath) {
  Remove-Item -Force $ShortcutPath
  Write-Host "Removed ULTRON auto-start shortcut:"
  Write-Host "  $ShortcutPath"
} else {
  Write-Host "No ULTRON auto-start shortcut found at:"
  Write-Host "  $ShortcutPath"
}
