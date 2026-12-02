param(
    [string]$SourceFolder = 'VUL-HIER-DE-BRONMAP-IN',
    [int]$IntervalMinutes = 15
)

# Runs under an account that DOES have delete permissions on the source folder (unlike
# KOPIEER-PROJECTEN-NAAR-SHARE.ps1, which only has copy permissions on the network
# share). Removes a project folder only after it has been copied, recognisable by
# the same flag file that KOPIEER-PROJECTEN-NAAR-SHARE.ps1 places in it.
# The placeholder value below ('VUL-HIER-DE-BRONMAP-IN' = 'fill in the source folder here') must be replaced.
$CopiedFlagName = 'overgezet.flag'

$ErrorActionPreference = 'Stop'
$logDirectory = Join-Path $PSScriptRoot 'logs'
New-Item $logDirectory -ItemType Directory -Force | Out-Null
$logPath = Join-Path $logDirectory ("opruiming-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

function Write-Log([string]$Text, [string]$Color = 'Gray') {
    $line = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
    Write-Host $line -ForegroundColor $Color
    Add-Content -Path $logPath -Value $line
}

if ($SourceFolder -eq 'VUL-HIER-DE-BRONMAP-IN') {
    Write-Log '[ERROR] First fill in $SourceFolder at the top of this script (the same source folder as in KOPIEER-PROJECTEN-NAAR-SHARE.ps1).' 'Red'
    exit 1
}

Write-Log "Background cleanup service started. Source: $SourceFolder | Interval: $IntervalMinutes minutes."

# Runs continuously until the process is terminated. A round that fails does not stop
# the whole service; the error is logged and the next round tries again.
while ($true) {
    try {
        if (-not (Test-Path $SourceFolder)) { throw "Source folder not found: $SourceFolder" }

        $projects = Get-ChildItem -Path $SourceFolder -Directory -ErrorAction SilentlyContinue
        $removed = 0
        foreach ($project in $projects) {
            # Only remove when KOPIEER-PROJECTEN-NAAR-SHARE.ps1 has confirmed that this
            # folder has already been copied successfully to the network share.
            $flagPath = Join-Path $project.FullName $CopiedFlagName
            if (-not (Test-Path $flagPath)) { continue }

            Remove-Item -Path $project.FullName -Recurse -Force
            Write-Log "Removed (already copied to the share): $($project.Name)" 'Green'
            $removed++
        }

        if ($removed -gt 0) {
            Write-Log "Round finished. Removed: $removed."
        }
    } catch {
        Write-Log "[ERROR] $($_.Exception.Message)" 'Red'
    }

    Start-Sleep -Seconds ($IntervalMinutes * 60)
}
