# Register a logon Task Scheduler task that applies a PL1 script automatically.
# Run from an elevated PowerShell (Run as Administrator).
#
# Example:
#   .\install_autostart.ps1 -Script set_pl1_9w.bat

param(
    [Parameter(Mandatory = $true)]
    [string]$Script
)

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Run this script as Administrator."
}

$folder = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $folder $Script

if (-not (Test-Path $target)) {
    Write-Error "Script not found: $target"
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$taskName = "N4020-PL1-Unlock"

$action = New-ScheduledTaskAction -Execute $target -WorkingDirectory $folder
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Principal $taskPrincipal -Settings $settings -Force | Out-Null

Write-Output "Registered scheduled task '$taskName'."
Write-Output "Runs at logon: $target"
Write-Output ""
Write-Output "NOTE: logon tasks do NOT re-apply after sleep/wake."
Write-Output "To remove: .\uninstall_autostart.ps1"
