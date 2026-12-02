$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$settingsPath = Join-Path $root 'data\settings.json'
$webPort = 8095
if (Test-Path $settingsPath) {
    $configured = (Get-Content $settingsPath -Raw | ConvertFrom-Json).web_port
    if ($null -ne $configured) { $webPort = [int]$configured }
}
$connection = Get-NetTCPConnection -LocalPort $webPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $connection) { Write-Host "The application is not running on TCP $webPort."; exit 0 }
$process = Get-CimInstance Win32_Process -Filter "ProcessId = $($connection.OwningProcess)"
if (-not $process -or -not ($process.ExecutablePath -like "$root\runtime\*")) {
    throw "TCP port $webPort is not used by this application; the process is left alone."
}
Write-Host "Stopping application (PID $($connection.OwningProcess))..."
Stop-Process -Id $connection.OwningProcess -Force
Write-Host 'Application stopped.'
