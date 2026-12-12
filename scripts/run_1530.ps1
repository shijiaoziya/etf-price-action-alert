# Daily 15:30 Price Action batch runner (Windows PowerShell 5.1)
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$LogDir = Join-Path $RootDir "logs"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}
$LogFile = Join-Path $LogDir "latest_run.log"

$PythonExe = "E:\Python\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

$StartTime = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$StartTime] Starting daily 15:30 full pipeline run..." | Out-File -FilePath $LogFile -Encoding utf8

& $PythonExe -m src.pipeline.run_daily --full *>> $LogFile
$ExitCode = $LASTEXITCODE

$EndTime = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$EndTime] Finished with exit code $ExitCode." | Out-File -FilePath $LogFile -Append -Encoding utf8

exit $ExitCode
