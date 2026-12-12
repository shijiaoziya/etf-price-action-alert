# Launch local web server (127.0.0.1:8765) if not running, then open browser
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$Port = 8765
$BaseUrl = "http://127.0.0.1:$Port"
$StatusUrl = "$BaseUrl/api/status"

$PythonExe = "E:\Python\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

function Test-ServerReady {
    param([string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    }
    catch {
        return $false
    }
}

if (-not (Test-ServerReady -Url $StatusUrl)) {
    Write-Host "Starting ETF Key Levels Radar server at $BaseUrl ..."
    Start-Process -FilePath $PythonExe `
        -ArgumentList "-m", "src.pipeline.server", "--host", "127.0.0.1", "--port", "$Port" `
        -WorkingDirectory $RootDir `
        -WindowStyle Minimized

    $Ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-ServerReady -Url $StatusUrl) {
            $Ready = $true
            break
        }
    }
    if (-not $Ready) {
        Write-Warning "Server did not respond within 10 seconds. Opening browser anyway..."
    }
}
else {
    Write-Host "Server already running at $BaseUrl."
}

Start-Process $BaseUrl
