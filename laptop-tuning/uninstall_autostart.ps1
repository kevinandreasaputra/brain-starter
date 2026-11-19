# Remove the N4020 PL1 logon task created by install_autostart.ps1.
# Run from an elevated PowerShell (Run as Administrator).

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Run this script as Administrator."
}

$task = Get-ScheduledTask -TaskName "N4020-PL1-Unlock" -ErrorAction SilentlyContinue
if ($task) {
    Unregister-ScheduledTask -TaskName "N4020-PL1-Unlock" -Confirm:$false
    Write-Output "Removed scheduled task 'N4020-PL1-Unlock'."
} else {
    Write-Output "Task 'N4020-PL1-Unlock' was not found. Nothing to do."
}
