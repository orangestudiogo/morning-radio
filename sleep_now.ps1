$ErrorActionPreference = "Continue"
$OutputDir = "C:\antigravity\tesla-morning-radio\output"
New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
$LogFile = Join-Path $OutputDir "power_schedule.log"

$ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
# 23:00 固定休眠已停用：改由 Windows 15 分鐘閒置睡眠 + termbridge keepawake.ps1 管理
Add-Content -Path $LogFile -Value "[$ts] Scheduled 23:00 S3 Sleep skipped (disabled; using 15-min idle sleep)" -Encoding UTF8
exit 0
