# Start KRIS automatically when you log in to Windows (current user only, no admin rights).
#
#   Enable:   powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1
#   Disable:  powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1 -Remove
#
# It only adds or removes one shortcut, "KRIS AI.lnk", in your personal Startup folder.
# KRIS then runs in the background without a window; open http://127.0.0.1:9123/ to chat.
param([switch]$Remove)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "KRIS AI.lnk"

if ($Remove) {
    if (Test-Path $shortcutPath) {
        Remove-Item $shortcutPath -Confirm:$false
        Write-Output "Autostart disabled (removed $shortcutPath)."
    } else {
        Write-Output "Autostart was not enabled."
    }
    return
}

$pythonw = Join-Path $projectRoot "venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    throw "Could not find $pythonw. Create the virtual environment first (see README)."
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "-m app.web --no-browser"
$shortcut.WorkingDirectory = $projectRoot
$shortcut.Description = "KRIS AI personal assistant (local only)"
$shortcut.Save()
Write-Output "Autostart enabled: KRIS will start in the background each time you log in."
Write-Output "Open http://127.0.0.1:9123/ to chat. To undo: scripts\autostart.ps1 -Remove"
