$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root 'runtime\python.exe'
$run = Join-Path $root 'run.py'
$logDirectory = Join-Path $root 'data\logs'
$stdoutLog = Join-Path $logDirectory 'start-stdout.log'
$stderrLog = Join-Path $logDirectory 'start-stderr.log'
$settingsPath = Join-Path $root 'data\settings.json'
$webPort = 8095
if (Test-Path $settingsPath) { $configured=(Get-Content $settingsPath -Raw | ConvertFrom-Json).web_port; if ($null -ne $configured) { $webPort=[int]$configured } }
if ($webPort -lt 1 -or $webPort -gt 65535) { throw 'web_port in data\settings.json must be between 1 and 65535.' }
New-Item $logDirectory -ItemType Directory -Force | Out-Null
function Get-PortOwner {
    $connection = Get-NetTCPConnection -LocalPort $webPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $connection) { return $null }
    $process = Get-Process -Id $connection.OwningProcess -ErrorAction SilentlyContinue
    [PSCustomObject]@{ Pid=$connection.OwningProcess; Process=$(if ($process) {$process.ProcessName} else {'unknown'}); Address=$connection.LocalAddress }
}
$owner = Get-PortOwner
if ($owner) {
    try {
        $response = Invoke-WebRequest "http://127.0.0.1:$webPort/login" -UseBasicParsing -TimeoutSec 5
        if ($response.StatusCode -eq 200) { Write-Host "The application is already running on TCP $webPort (PID $($owner.Pid), process $($owner.Process))." -ForegroundColor Green; exit 0 }
    } catch { }
    Write-Host "[ERROR] TCP $webPort is in use by PID $($owner.Pid), process $($owner.Process), address $($owner.Address)." -ForegroundColor Red
    Write-Host 'Run INSTALLATIE.bat again as administrator if this is a leftover IIS binding.'
    exit 1
}
Remove-Item $stdoutLog,$stderrLog -Force -ErrorAction SilentlyContinue
$process = Start-Process -FilePath $python -ArgumentList ('"{0}"' -f $run) -WorkingDirectory $root -WindowStyle Minimized -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -PassThru
Write-Host "Process started: PID $($process.Id). Waiting for TCP $webPort..."
for ($attempt=1; $attempt -le 30; $attempt++) {
    Start-Sleep -Milliseconds 500
    $process.Refresh()
    if ($process.HasExited) { Write-Host "[ERROR] Python stopped during startup with exit code $($process.ExitCode)." -ForegroundColor Red; if (Test-Path $stderrLog) { Get-Content $stderrLog -Tail 30 }; exit 1 }
    if (Get-PortOwner) {
        try { $response=Invoke-WebRequest "http://127.0.0.1:$webPort/login" -UseBasicParsing -TimeoutSec 3; if ($response.StatusCode -eq 200) { Write-Host "Application ready at http://127.0.0.1:$webPort (PID $($process.Id))." -ForegroundColor Green; exit 0 } } catch { }
    }
}
Write-Host '[ERROR] The process is running, but the web port is still not responding after 15 seconds.' -ForegroundColor Red
Write-Host "Check $stderrLog and data\logs\application.log."
exit 1
