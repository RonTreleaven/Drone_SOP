param(
    [string]$TaskName = "DroneSOP-AirspaceRefresh-56Day",
    [string]$Time = "06:00",
    [string]$StartDate = "",
    [string]$TaskDescription = "Refresh Drone SOP airspace data every 56 days (8-week cadence)."
)

$timePattern = '^(?:[01]\d|2[0-3]):[0-5]\d$'
if ($Time -notmatch $timePattern) {
    throw "Time must be in 24-hour HH:mm format, for example 06:00 or 18:30."
}

$scriptRoot = Split-Path -Parent $PSCommandPath
$runnerPath = Join-Path $scriptRoot "monthly_refresh_airspace.ps1"
if (-not (Test-Path $runnerPath)) {
    throw "Runner script not found at: $runnerPath"
}

$anchor = [datetime]::new(2026, 12, 24)
$timeOfDay = [datetime]::ParseExact($Time, "HH:mm", [System.Globalization.CultureInfo]::InvariantCulture).TimeOfDay
if ($StartDate) {
    $start = [datetime]::ParseExact($StartDate, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture)
} else {
    $start = $anchor
    while ($start.Add($timeOfDay) -le (Get-Date)) {
        $start = $start.AddDays(56)
    }
}
if ($start -lt $anchor -or (($start - $anchor).Days % 56) -ne 0) {
    throw "StartDate must be a DAH cycle date on the 56-day cadence beginning 2026-12-24."
}
$nextRun = $start.Add($timeOfDay)
if ($nextRun -le (Get-Date)) {
    throw "The first task run must be in the future."
}
$effectiveUtc = [datetime]::SpecifyKind($start.AddHours(9).AddMinutes(1), [DateTimeKind]::Utc)
if ($nextRun.ToUniversalTime() -lt $effectiveUtc) {
    throw "The first task run must be after the DAH becomes effective at 09:01 UTC."
}
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runnerPath`" -RequireFreshSources"
$trigger = New-ScheduledTaskTrigger -Weekly -WeeksInterval 8 -DaysOfWeek $start.DayOfWeek -At $nextRun
$trigger.StartBoundary = $nextRun.ToString("yyyy-MM-ddTHH:mm:ss")
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $TaskDescription | Out-Null

$taskInfo = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Scheduled task '$TaskName' registered."
Write-Host "Cadence       : Every 8 weeks (56 days)"
Write-Host "First run     : $nextRun"
Write-Host "Next run time : $($taskInfo.NextRunTime)"
Write-Host "Last run time : $($taskInfo.LastRunTime)"
Write-Host "Runner script : $runnerPath"