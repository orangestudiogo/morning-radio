param(
    [int]$UntilHour = 7,
    [int]$UntilMinute = 0
)

$ErrorActionPreference = "SilentlyContinue"

Add-Type -Namespace Win32AwakeWindow -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'

$ES_CONTINUOUS = [uint32]0x80000000
$ES_SYSTEM_REQUIRED = [uint32]0x00000001
$HOLD_FLAGS = $ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED

$deadline = (Get-Date).Date.AddHours($UntilHour).AddMinutes($UntilMinute)
if ((Get-Date) -ge $deadline) {
    exit 0
}

$logFile = "C:\antigravity\tesla-morning-radio\output\keep_awake.log"
New-Item -ItemType Directory -Path (Split-Path $logFile) -Force | Out-Null
Add-Content -Path $logFile -Value ("[{0}] Holding system awake until {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $deadline.ToString("HH:mm")) -Encoding UTF8

try {
    while ((Get-Date) -lt $deadline) {
        [Win32AwakeWindow.Power]::SetThreadExecutionState($HOLD_FLAGS) | Out-Null
        $rem = [int][Math]::Ceiling(($deadline - (Get-Date)).TotalSeconds)
        if ($rem -le 0) { break }
        Start-Sleep -Seconds ([Math]::Min(30, $rem))
    }
} finally {
    [Win32AwakeWindow.Power]::SetThreadExecutionState($ES_CONTINUOUS) | Out-Null
    Add-Content -Path $logFile -Value ("[{0}] Released awake lock (normal Windows sleep resumed)" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss")) -Encoding UTF8
}
