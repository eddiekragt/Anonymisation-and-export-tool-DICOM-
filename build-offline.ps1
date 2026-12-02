$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$output = Join-Path $PSScriptRoot "dist\DICOM-Anonimiseringsexport-Offline-Windows-Server-2022-port-8095"
$archive = "$output.zip"
$runtimeSource = Join-Path $root "DCMWL-Viewer-Offline-Windows-Server-2022\runtime"
$wheels = Join-Path $root "offline\wheels"

if (Test-Path $output) { Remove-Item $output -Recurse -Force }
New-Item $output -ItemType Directory | Out-Null
New-Item (Join-Path $output "data") -ItemType Directory -Force | Out-Null
Copy-Item "$PSScriptRoot\dicom_export" $output -Recurse
Copy-Item "$PSScriptRoot\config-source" $output -Recurse
Copy-Item "$PSScriptRoot\offline-assets" $output -Recurse
Copy-Item "$PSScriptRoot\run.py", `
    "$PSScriptRoot\START.bat", `
    "$PSScriptRoot\STOP.bat", `
    "$PSScriptRoot\START-APPLICATIE.ps1", `
    "$PSScriptRoot\STOP-APPLICATIE.ps1", `
    "$PSScriptRoot\START-ZONDER-BROWSER.bat", `
    "$PSScriptRoot\INSTALLATIE.bat", `
    "$PSScriptRoot\INSTALLEER.ps1", `
    "$PSScriptRoot\INITIALISEER-BEHEER.py", `
    "$PSScriptRoot\CONTROLEER-PAKKET.ps1", `
    "$PSScriptRoot\CONTROLEER-RUNTIME.py", `
    "$PSScriptRoot\LDAP-AUTH.ps1", `
    "$PSScriptRoot\requirements.txt", `
    "$PSScriptRoot\settings.example.json", `
    "$PSScriptRoot\README.md", `
    "$PSScriptRoot\README.nl.md", `
    "$PSScriptRoot\README.txt", `
    "$PSScriptRoot\LEESMIJ.txt", `
    "$PSScriptRoot\DEPLOYMENT.md", `
    "$PSScriptRoot\DEPLOYMENT.nl.md" $output
Copy-Item $runtimeSource "$output\runtime" -Recurse
Copy-Item "$PSScriptRoot\settings.example.json" "$output\data\settings.json"
Get-ChildItem (Join-Path $output 'dicom_export') -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
Get-ChildItem (Join-Path $output 'dicom_export') -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | Remove-Item -Force

$weasis = Join-Path $output "offline-assets\Weasis-4.7.2-portable-x86-64.zip"
$expectedWeasisHash = "d945446efd20f27cd1f376e08d8354243dda2e18c041d80b59b1996017fc1f53"
$actualWeasisHash = (Get-FileHash $weasis -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualWeasisHash -ne $expectedWeasisHash) { throw "Weasis portable ZIP checksum is invalid." }

$sitePackages = Join-Path $output "runtime\Lib\site-packages"
New-Item $sitePackages -ItemType Directory -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
$required = @("blinker-*.whl", "click-*.whl", "flask-*.whl", "itsdangerous-*.whl", "jinja2-*.whl", "markupsafe-*.whl", "pydicom-*.whl", "pynetdicom-*.whl", "waitress-*.whl", "werkzeug-*.whl")
foreach ($pattern in $required) {
    $wheel = Get-ChildItem $wheels -Filter $pattern | Select-Object -First 1
    if (-not $wheel) { throw "Offline wheel missing: $pattern" }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($wheel.FullName, $sitePackages, $true)
}

$pth = @("python312.zip", ".", "Lib\site-packages", "..", "import site")
Set-Content "$output\runtime\python312._pth" $pth -Encoding ASCII
if (Test-Path $archive) { Remove-Item $archive -Force }
Compress-Archive -Path $output -DestinationPath $archive -CompressionLevel Optimal
Write-Host "Offline package created: $archive"
