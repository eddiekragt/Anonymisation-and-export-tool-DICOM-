$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$weasis = Join-Path $root "offline-assets\Weasis-4.7.2-portable-x86-64.zip"
$expected = "d945446efd20f27cd1f376e08d8354243dda2e18c041d80b59b1996017fc1f53"

if (-not (Test-Path $weasis)) { throw "Weasis portable ZIP is missing." }
$actual = (Get-FileHash $weasis -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $expected) { throw "Weasis portable ZIP checksum is invalid: $actual" }


if (-not (Test-Path (Join-Path $root "runtime\python.exe"))) {
    throw "Offline Python runtime is missing."
}
foreach ($requiredFile in 'run.py','START.bat','START-APPLICATIE.ps1','INSTALLEER.ps1','INITIALISEER-BEHEER.py','LDAP-AUTH.ps1','settings.example.json') {
    if (-not (Test-Path (Join-Path $root $requiredFile))) { throw "Required start file is missing: $requiredFile" }
}

Write-Host "Package check passed."
Write-Host "Weasis 4.7.2 SHA-256: $actual"
exit 0
