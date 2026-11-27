# Keeps the dashboard running through Windows Task Scheduler (no admin rights needed).
#
#   powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1          set it up (or update it)
#   powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1 -Remove  undo it
#
# Triggers: at log-in; every 5 minutes (starts it again if it stopped; does nothing
# if it is running, and run.py exits at once if the dashboard already answers);
# 14:25 Monday-Friday with "wake the computer", before the 14:30 UK US open.
param([switch]$Remove)

$name = "Trading dashboard"
$root = Split-Path -Parent $PSScriptRoot

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed the '$name' task."
    exit 0
}

$action = New-ScheduledTaskAction -Execute (Join-Path $root ".venv\Scripts\pythonw.exe") -Argument "run.py" -WorkingDirectory $root
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$watch = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$wake = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At "14:25"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -WakeToRun -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName $name -Action $action -Trigger @($logon, $watch, $wake) -Settings $settings -Force | Out-Null
Write-Output "The '$name' task is set up: at log-in, every 5 minutes if it stopped, and 14:25 on weekdays (wakes the laptop)."
Write-Output "For the wake-up to work, allow wake timers: Power Options > Change advanced power settings > Sleep > Allow wake timers."
