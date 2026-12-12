# Register Windows Scheduled Task: ETF_KeyLevels_Daily_1530 (Mon-Fri 15:30)
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = "ETF_KeyLevels_Daily_1530",
    [string]$RunTime = "15:30"
)

$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$ScriptPath = Join-Path $PSScriptRoot "run_1530.ps1"

if (-not (Test-Path $ScriptPath)) {
    Write-Error "Runner script not found: $ScriptPath"
    exit 1
}

$ActionArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptPath`""
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ActionArgs -WorkingDirectory $RootDir
$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $RunTime
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

if ($PSCmdlet.ShouldProcess($TaskName, "Register scheduled task (Mon-Fri $RunTime -> $ScriptPath)")) {
    try {
        Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $Action `
            -Trigger $Trigger `
            -Settings $Settings `
            -Description "A股ETF价格行为学关键位雷达每日15:30自动跑批任务" `
            -Force | Out-Null

        Write-Host "[OK] Scheduled task '$TaskName' registered (Mon-Fri $RunTime)."
        Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State | Format-Table -AutoSize
    }
    catch {
        Write-Warning "Failed to register scheduled task '$TaskName': $($_.Exception.Message)"
        Write-Host "Hint: If permission is denied, please open PowerShell as Administrator and re-run:"
        Write-Host "  powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`""
        exit 1
    }
}
