$ErrorActionPreference = "Stop"

# 1. Power plan: 15-min idle sleep & 15-min unattended sleep on AC (avoids 2-min premature re-sleep after RTC wake AND avoids never-sleeping when set to 0), allow RTC wake timers
powercfg /change standby-timeout-ac 15
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP 7bc4a2f9-d8fc-4469-b07b-33eb785aaca0 900
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /setactive SCHEME_CURRENT

# 2. Remove old one-time/weekend-only tasks and deprecated 23:00 forced sleep task if present
foreach ($old in @("TeslaMorningRadioE2ETest", "TeslaMorningRadioWeekendWake", "TeslaMorningRadioSat1219", "TeslaMorningRadioSun1220", "TeslaMorningRadioNightSleep")) {
    Unregister-ScheduledTask -TaskName $old -Confirm:$false -ErrorAction SilentlyContinue
}

# 4. Daily 7-days-a-week (year-round) 05:00 primary + 05:15 backup wake/radio triggers (MultipleInstances=IgnoreNew prevents double-run)
$actDaily = New-ScheduledTaskAction -Execute "powershell.exe" -Argument '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "C:\antigravity\tesla-morning-radio\run_daily_agent.ps1"'
$trigDailyPrimary = New-ScheduledTaskTrigger -Daily -At "05:00"
$trigDailyBackup = New-ScheduledTaskTrigger -Daily -At "05:15"
$prinDaily = New-ScheduledTaskPrincipal -UserId "user" -LogonType S4U -RunLevel Highest
$setDaily = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) -RestartCount 1 -RestartInterval (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "TeslaMorningRadioDaily" -Action $actDaily -Trigger @($trigDailyPrimary, $trigDailyBackup) -Principal $prinDaily -Settings $setDaily -Force | Out-Null

Write-Host "=== SCHEDULED TASKS ==="
foreach ($name in @("TeslaMorningRadioDaily")) {
    $t = Get-ScheduledTask -TaskName $name
    $info = Get-ScheduledTaskInfo -TaskName $name
    Write-Host ("{0} | State={1} | Logon={2} | WakeToRun={3} | StartWhenAvail={4} | NextRun={5}" -f $name, $t.State, $t.Principal.LogonType, $t.Settings.WakeToRun, $t.Settings.StartWhenAvailable, $info.NextRunTime)
}
Write-Host "=== WAKE TIMERS ==="
powercfg /waketimers
