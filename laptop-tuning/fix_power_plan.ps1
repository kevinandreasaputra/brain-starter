# Fix the active power plan for better sustained performance.
#
# Your custom "poopaids_copy" plan forces Minimum processor state = 100% on AC.
# That pins clocks high at idle, adds heat, and reduces turbo headroom.
# This sets min to 5% on both AC and DC, keeps max at 100%, and keeps
# system cooling policy = Active (fan ramps up instead of clock throttling).
#
# Run from an elevated PowerShell (Run as Administrator).

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Run this script as Administrator."
}

Write-Output "Current plan:"
powercfg /getactivescheme

powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMIN 5
powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMIN 5
powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX 100
powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX 100
powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR SYSCOOLPOL 1
powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR SYSCOOLPOL 1

# Commit the change to the active scheme.
$plan = (powercfg /getactivescheme | Select-String 'GUID: ([0-9a-f-]+)').Matches.Groups[1].Value
powercfg /setactive $plan

Write-Output ""
Write-Output "Done. Active plan: min CPU 5%, max 100%, cooling Active (AC and DC)."
Write-Output ""
Write-Output "To restore the previous behaviour, set Minimum processor state back"
Write-Output "to 100% in Control Panel > Power Options > Change plan settings >"
Write-Output "Change advanced power settings > Processor power management."
