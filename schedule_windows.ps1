param(
    [Parameter(Mandatory=$true)][ValidateSet('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')][string]$Weekday,
    [Parameter(Mandatory=$true)][ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]$')][string]$Time,
    [string]$TaskName = 'Paper-Tracker Weekly',
    [switch]$Register
)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$python = (Get-Command python.exe -ErrorAction Stop).Source
$config = Join-Path $project 'config.yaml'
if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { throw "Missing config.yaml: $config" }
$settings = Get-Content -LiteralPath $config -Raw
if ($settings -match '(?m)^\s*mode:\s*codex\s*(?:#.*)?$') { throw 'Codex mode uses a Codex scheduled task, not Windows Task Scheduler.' }
$entry = Join-Path $project 'src\main.py'
$arguments = '"' + $entry + '" --mode production --config "' + $config + '"'
$at = [datetime]::Today.Add([timespan]::Parse($Time))
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $Register) {
    [pscustomobject]@{ TaskName=$TaskName; Weekday=$Weekday; Time=$Time; User=$user; Python=$python; WorkingDirectory=$project; Config=$config; Action=$arguments }
    exit 0
}
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekday -At $at
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
[pscustomobject]@{ TaskName=$task.TaskName; State=$task.State; User=$task.Principal.UserId; NextRunTime=$info.NextRunTime; WorkingDirectory=$task.Actions[0].WorkingDirectory; Action=$task.Actions[0].Arguments }
