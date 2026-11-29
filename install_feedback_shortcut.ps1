param(
    [switch]$Preview,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
if ($Preview -and $Remove) { throw 'Choose either -Preview or -Remove.' }

$project = $PSScriptRoot
$editor = Join-Path $project 'src\feedback_editor.py'
if (-not (Test-Path -LiteralPath $editor -PathType Leaf)) { throw "Feedback editor not found: $editor" }
$python = (Get-Command python.exe -ErrorAction Stop).Source
$programs = [Environment]::GetFolderPath('Programs')
if (-not $programs) { throw 'Current user Start Menu Programs folder was not found.' }
$shortcutPath = Join-Path $programs 'PTF - Paper Tracker Feedback.lnk'
$marker = 'Paper Tracker feedback editor (managed by install_feedback_shortcut.ps1)'
$shell = New-Object -ComObject WScript.Shell

function Test-OwnedShortcut {
    param($Shortcut)
    return ($Shortcut.Description -eq $marker -and
            [System.IO.Path]::GetFileName($Shortcut.Arguments.Trim('"')) -eq 'feedback_editor.py')
}

if (Test-Path -LiteralPath $shortcutPath) {
    $existing = $shell.CreateShortcut($shortcutPath)
    if (-not (Test-OwnedShortcut $existing)) {
        throw "A different shortcut already uses this name: $shortcutPath. It was not changed."
    }
}

if ($Remove) {
    if (Test-Path -LiteralPath $shortcutPath) {
        Remove-Item -LiteralPath $shortcutPath -Force
        Write-Output "Removed: $shortcutPath"
    } else {
        Write-Output "No PTF shortcut is installed."
    }
    return
}

$details = [pscustomobject]@{
    Name = 'PTF - Paper Tracker Feedback'
    Path = $shortcutPath
    Target = $python
    Arguments = '"' + $editor + '"'
    WorkingDirectory = $project
    Scope = 'Current user only'
}
if ($Preview) {
    $details
    return
}

$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $details.Target
$shortcut.Arguments = $details.Arguments
$shortcut.WorkingDirectory = $details.WorkingDirectory
$shortcut.Description = $marker
$shortcut.Save()
Write-Output "Installed: $shortcutPath"
Write-Output 'Open with Win, type PTF, then press Enter. Close the terminal window or press Ctrl+C to stop the editor.'
