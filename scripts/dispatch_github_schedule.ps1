param(
    [ValidateSet('intraday', 'daily')]
    [string]$Mode = 'intraday'
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = 'shijiaoziya/etf-price-action-alert'
$LogDir = 'D:\做单提醒\logs'
$LogFile = Join-Path $LogDir 'github_dispatch.log'
$PythonExe = 'E:\Python\python.exe'
$StaleScript = 'D:\做单提醒\scripts\check_intraday_stale.py'
$ReportBaseUrl = 'https://shijiaoziya.github.io/etf-price-action-alert/data/latest_report.json'

if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

function Get-CstNow {
    return [System.TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
}

function Write-DispatchLog {
    param([string]$Message)
    $ts = (Get-CstNow).ToString('yyyy-MM-dd HH:mm:ss +08:00')
    $line = "[$ts] [$Mode] $Message"
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Output $line
}

function Resolve-GhExe {
    $cmd = Get-Command gh.exe -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $fallback = 'C:\Program Files\GitHub CLI\gh.exe'
    if (Test-Path $fallback) {
        return $fallback
    }
    throw 'gh.exe not found in PATH or C:\Program Files\GitHub CLI\gh.exe'
}

try {
    $ghExe = Resolve-GhExe
    $workflowFile = if ($Mode -eq 'intraday') { 'intraday_1h.yml' } else { 'daily_1530.yml' }

    # 1. Deduplication: skip if same workflow already has an in-progress run
    $inProgressRaw = & $ghExe run list --repo $Repo --workflow $workflowFile --status in_progress --limit 1 --json databaseId,status 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-DispatchLog "ERROR: gh run list failed (exit=$LASTEXITCODE): $inProgressRaw"
        exit 1
    }
    $inProgressRuns = @()
    if (-not [string]::IsNullOrWhiteSpace($inProgressRaw)) {
        $parsed = $inProgressRaw | ConvertFrom-Json
        if ($parsed -is [System.Array]) {
            $inProgressRuns = $parsed
        } elseif ($null -ne $parsed) {
            $inProgressRuns = @($parsed)
        }
    }
    if ($inProgressRuns.Count -gt 0) {
        $runId = $inProgressRuns[0].databaseId
        Write-DispatchLog "already_in_progress (workflow=$workflowFile, run_id=$runId) -> skipped"
        exit 0
    }

    if ($Mode -eq 'intraday') {
        if (-not (Test-Path $PythonExe)) {
            throw "Python not found at $PythonExe"
        }
        $staleRaw = & $PythonExe $StaleScript 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-DispatchLog "ERROR: check_intraday_stale.py failed (exit=$LASTEXITCODE): $staleRaw"
            exit 1
        }
        $staleJsonLine = ($staleRaw | Select-Object -Last 1)
        $staleObj = $staleJsonLine | ConvertFrom-Json
        if ($staleObj.should_run -eq $true) {
            $dispatchOut = & $ghExe workflow run $workflowFile --repo $Repo 2>&1
            if ($LASTEXITCODE -ne 0) {
                Write-DispatchLog "ERROR: gh workflow run $workflowFile failed (exit=$LASTEXITCODE): $dispatchOut"
                exit 1
            }
            Write-DispatchLog "dispatched $workflowFile (reason=$($staleObj.reason), slot=$($staleObj.snapshot_slot), market=$($staleObj.market_latest_1h), published=$($staleObj.published_latest_1h))"
            exit 0
        } else {
            Write-DispatchLog "$($staleObj.reason) -> skipped (slot=$($staleObj.snapshot_slot), market=$($staleObj.market_latest_1h), published=$($staleObj.published_latest_1h))"
            exit 0
        }
    } else {
        $todayCst = (Get-CstNow).ToString('yyyy-MM-dd')
        $epoch = [int][double]::Parse((Get-Date -Date ([DateTime]::UtcNow) -UFormat %s))
        $url = "${ReportBaseUrl}?t=$epoch"
        $alreadyPostClose = $false
        try {
            $report = Invoke-RestMethod -Uri $url -Method Get -TimeoutSec 10 -Headers @{ 'Cache-Control' = 'no-cache' }
            if ($null -ne $report -and $report.trading_date -eq $todayCst -and $report.update_mode -eq 'post_close') {
                $alreadyPostClose = $true
            }
        } catch {
            Write-DispatchLog "WARN: failed to fetch latest_report.json ($($_.Exception.Message)); proceeding with dispatch check"
        }

        if ($alreadyPostClose) {
            Write-DispatchLog "already_post_close -> skipped (trading_date=$todayCst)"
            exit 0
        }

        $dispatchOut = & $ghExe workflow run $workflowFile --repo $Repo 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-DispatchLog "ERROR: gh workflow run $workflowFile failed (exit=$LASTEXITCODE): $dispatchOut"
            exit 1
        }
        Write-DispatchLog "dispatched $workflowFile (today_cst=$todayCst)"
        exit 0
    }
} catch {
    Write-DispatchLog "FATAL: $($_.Exception.Message)"
    exit 1
}
