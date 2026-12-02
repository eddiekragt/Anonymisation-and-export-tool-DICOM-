$ErrorActionPreference = 'Stop'
$settingsPath = Join-Path $PSScriptRoot 'data\settings.json'
$settingsExamplePath = Join-Path $PSScriptRoot 'settings.example.json'
if (-not (Test-Path $settingsPath)) {
    New-Item (Split-Path $settingsPath -Parent) -ItemType Directory -Force | Out-Null
    if (Test-Path $settingsExamplePath) {
        Copy-Item $settingsExamplePath $settingsPath
    } else {
        '{}' | Set-Content $settingsPath -Encoding UTF8
    }
}
$webPort = 8095
if (Test-Path $settingsPath) {
    $configured = (Get-Content $settingsPath -Raw | ConvertFrom-Json).web_port
    if ($null -ne $configured) { $webPort = [int]$configured }
}
$enteredPort = Read-Host "Enter the desired web port (Enter = $webPort)"
if (-not [string]::IsNullOrWhiteSpace($enteredPort)) {
    if ($enteredPort -notmatch '^\d+$' -or [int]$enteredPort -lt 1 -or [int]$enteredPort -gt 65535) { throw 'The web port must be a number between 1 and 65535.' }
    $webPort = [int]$enteredPort
    $settings = Get-Content $settingsPath -Raw | ConvertFrom-Json
    if ($settings.PSObject.Properties.Name -contains 'web_port') {
        $settings.web_port = $webPort
    } else {
        $settings | Add-Member -NotePropertyName web_port -NotePropertyValue $webPort
    }
    $settings | ConvertTo-Json -Depth 20 | Set-Content $settingsPath -Encoding UTF8
}
if ($webPort -lt 1 -or $webPort -gt 65535) { throw 'web_port in data\settings.json must be between 1 and 65535.' }
$dataDirectory = Join-Path $PSScriptRoot 'data'
$logDirectory = Join-Path $dataDirectory 'logs'
New-Item $logDirectory -ItemType Directory -Force | Out-Null
$logPath = Join-Path $logDirectory ("installatie-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
Start-Transcript -Path $logPath -Force | Out-Null
trap { Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red; Stop-Transcript | Out-Null; exit 1 }
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run INSTALLATIE.bat as administrator.' }
$appcmd = Join-Path $env:WINDIR 'System32\inetsrv\appcmd.exe'
if (Test-Path $appcmd) {
    $legacySite = & $appcmd list site /name:"DICOM Anonimiseringsexport"
    if ($legacySite) {
        Write-Host "Old IIS site found: $legacySite"
        & $appcmd stop site /site.name:"DICOM Anonimiseringsexport" | Out-Null
        & $appcmd delete site /site.name:"DICOM Anonimiseringsexport" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'The old IIS site could not be removed.' }
        Write-Host 'Old IIS site and binding on TCP 8075 removed.'
    }
    $legacyPool = & $appcmd list apppool /name:"DICOMAnonimiseringsexport"
    if ($legacyPool) { & $appcmd delete apppool /apppool.name:"DICOMAnonimiseringsexport" | Out-Null }
}
$occupied = Get-NetTCPConnection -LocalPort $webPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($occupied) { throw "TCP port $webPort is already in use by process $($occupied.OwningProcess)." }
$ruleName = "DICOM Anonimiseringsexport TCP $webPort"
$existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
if (-not $existing) { New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $webPort -Profile Domain | Out-Null }
$effective = Get-NetFirewallRule -DisplayName $ruleName
Write-Host "Firewall rule name=$ruleName enabled=$($effective.Enabled) profile=$($effective.Profile) port=$webPort"
if ($effective.Enabled -ne 'True') { throw 'The firewall rule is not active.' }
& (Join-Path $PSScriptRoot 'runtime\python.exe') (Join-Path $PSScriptRoot 'INITIALISEER-BEHEER.py')
if ($LASTEXITCODE -ne 0) { throw 'The local administrator account could not be initialised.' }

# data\exports.sqlite3 has just been created by this elevated (Administrator) process.
# START.bat normally runs without elevation; without the correction below that process
# can then run into "attempt to write a readonly database" because it is not allowed
# to modify the newly created database files. Therefore explicitly grant broad write
# permissions on the data folder and remove any read-only attribute.
attrib -R (Join-Path $dataDirectory '*') /S /D 2>$null
& icacls $dataDirectory /reset /T /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The write permissions on the data folder could not be reset.' }
& icacls $dataDirectory /grant '*S-1-5-32-545:(OI)(CI)M' /T /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The write permissions on the data folder could not be extended.' }

Write-Host "Installation succeeded. After START.bat the application listens directly on TCP $webPort." -ForegroundColor Green
Write-Host "Installation log: $logPath"
Stop-Transcript | Out-Null
