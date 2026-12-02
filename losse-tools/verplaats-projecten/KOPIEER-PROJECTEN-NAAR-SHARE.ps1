param(
    [string]$SourceFolder = 'VUL-HIER-DE-BRONMAP-IN',
    [string]$DestinationFolder = 'VUL-HIER-DE-NETWERKSHARE-IN',
    [int]$IntervalMinutes = 15
)

# The account this script runs under only has copy permissions on the network
# share, no delete permissions. This script therefore copies (instead of moving)
# and, after a successful copy, places a flag file in the source folder.
# A separate second script - running under an account that IS allowed to delete -
# checks for that flag file and only then cleans up the source folder.
# The placeholder values below ('VUL-HIER-DE-...' = 'fill in here') must be replaced.
$CopiedFlagName = 'overgezet.flag'

$ErrorActionPreference = 'Stop'
$logDirectory = Join-Path $PSScriptRoot 'logs'
New-Item $logDirectory -ItemType Directory -Force | Out-Null
$logPath = Join-Path $logDirectory ("verplaatsing-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

function Write-Log([string]$Text, [string]$Color = 'Gray') {
    $line = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
    Write-Host $line -ForegroundColor $Color
    Add-Content -Path $logPath -Value $line
}

if ($SourceFolder -eq 'VUL-HIER-DE-BRONMAP-IN' -or $DestinationFolder -eq 'VUL-HIER-DE-NETWERKSHARE-IN') {
    Write-Log '[ERROR] First fill in $SourceFolder and $DestinationFolder at the top of this script.' 'Red'
    exit 1
}

Write-Log "Background service started. Source: $SourceFolder | Destination: $DestinationFolder | Interval: $IntervalMinutes minutes."

# Runs continuously until the process is terminated (e.g. on sign-out/restart or
# via Task Manager). A round that fails (e.g. share temporarily unreachable) does not
# stop the whole background service; the error is logged and the next round tries
# again.
while ($true) {
    try {
        if (-not (Test-Path $SourceFolder)) { throw "Source folder not found: $SourceFolder" }
        if (-not (Test-Path $DestinationFolder)) { throw "Destination not reachable: $DestinationFolder" }

        $projects = Get-ChildItem -Path $SourceFolder -Directory -ErrorAction SilentlyContinue
        $copied = 0
        $skipped = 0
        foreach ($project in $projects) {
            # project_rapport.csv only appears once the whole batch export of that project
            # is finished (see dicom_export/jobs.py: write_project_overview). Folders without
            # this file are still in progress and must not be copied.
            $reportPath = Join-Path $project.FullName 'project_rapport.csv'
            if (-not (Test-Path $reportPath)) { $skipped++; continue }

            # Already copied earlier; wait until the cleanup script (other account)
            # removes the source folder. Do not copy again.
            $flagPath = Join-Path $project.FullName $CopiedFlagName
            if (Test-Path $flagPath) { continue }

            $target = Join-Path $DestinationFolder $project.Name
            if (Test-Path $target) {
                $target = Join-Path $DestinationFolder ("{0}-{1}" -f $project.Name, (Get-Date -Format 'yyyyMMdd-HHmmss'))
                Write-Log "Name already exists at the destination; copied as $(Split-Path $target -Leaf)" 'Yellow'
            }

            Copy-Item -Path $project.FullName -Destination $target -Recurse -Force
            "Copied to: $target`nTime: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" | Set-Content -Path $flagPath
            Write-Log "Copied: $($project.Name) -> $target (ready for cleanup by the second script)" 'Green'
            $copied++
        }

        if ($copied -gt 0 -or $skipped -gt 0) {
            Write-Log "Round finished. Copied: $copied. Still in progress (skipped): $skipped."
        }
    } catch {
        Write-Log "[ERROR] $($_.Exception.Message)" 'Red'
    }

    Start-Sleep -Seconds ($IntervalMinutes * 60)
}
