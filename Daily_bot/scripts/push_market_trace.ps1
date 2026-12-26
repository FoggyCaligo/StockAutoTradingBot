param([switch]$DryRun)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..\..')
$git = 'C:\Program Files\Git\cmd\git.exe'
$kst = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
$date = [TimeZoneInfo]::ConvertTimeFromUtc([datetime]::UtcNow, $kst).ToString('yyyyMMdd')
# Keep Kiwoom and Toss exports separate; never overwrite another provider's day.
$provider = 'kiwoom'
$envFile = 'Daily_bot/.env'
if (Test-Path -LiteralPath $envFile) {
    $providerLine = Get-Content -LiteralPath $envFile | Where-Object { $_ -match '^\s*BROKER_PROVIDER\s*=' } | Select-Object -Last 1
    if ($providerLine) { $provider = ($providerLine -split '=',2)[1].Trim().ToLowerInvariant() }
}
if ($provider -notin @('kiwoom','toss')) { throw "Unsupported real-record provider: $provider" }
$recordDir = if ($provider -eq 'toss') { 'Daily_bot/logs/toss' } else { 'Daily_bot/logs' }
$candidatePaths = @(
    "$recordDir/market_traces_$date.csv",
    "$recordDir/fills_$date.csv"
)
$paths = @($candidatePaths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
$log = Join-Path (Get-Location).Path "Daily_bot\logs\push_market_trace_$date.tmp"

function Invoke-Git {
    & $git @args
    if ($LASTEXITCODE -ne 0) { throw "git $($args[0]) failed with exit code $LASTEXITCODE" }
}

function Write-RunLog($message) {
    $line = "$(Get-Date -Format o) $message"
    if ($DryRun) { Write-Host $line }
    else { Add-Content -LiteralPath $log -Value $line }
}

$index = Join-Path ([IO.Path]::GetTempPath()) ("market-trace-" + [guid]::NewGuid())
try {
    if ((Get-Date).DayOfWeek -notin @('Saturday', 'Sunday')) {
        for ($attempt = 1; $attempt -le 3 -and $paths.Count -lt $candidatePaths.Count; $attempt++) {
            Write-RunLog "WARNING missing daily record(s): $(@($candidatePaths | Where-Object { $_ -notin $paths }) -join ', ')"
            if ($DryRun) { break }
            Start-Sleep -Seconds 30
            $paths = @($candidatePaths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
        }
    }
    $missingFills = ($paths.Count -gt 0 -and $candidatePaths[1] -notin $paths)
    if ($paths.Count -eq 0) {
        Write-RunLog "No market trace or confirmed fill CSV for $date"
        exit 0
    }
    $env:GIT_INDEX_FILE = $index
    $env:GIT_TERMINAL_PROMPT = '0'
    $env:GCM_INTERACTIVE = 'Never'

    Invoke-Git fetch --no-tags --no-write-fetch-head origin +refs/heads/main:refs/remotes/origin/main
    $parent = Invoke-Git rev-parse refs/remotes/origin/main
    Invoke-Git read-tree $parent
    foreach ($path in $paths) {
        Invoke-Git add --force -- $path
    }
    $tree = Invoke-Git write-tree
    if ($tree -eq (Invoke-Git rev-parse "$parent^{tree}")) {
        Write-RunLog "$($paths -join ', ') already match origin/main"
        if ($missingFills) { exit 1 }
        exit 0
    }
    $changed = @(Invoke-Git diff-tree --no-commit-id --name-only -r $parent $tree)
    $allowed = @{}
    foreach ($path in $paths) { $allowed[$path] = $true }
    if ($changed.Count -eq 0 -or @($changed | Where-Object { -not $allowed.ContainsKey($_) }).Count -ne 0) {
        throw 'Unexpected paths in the daily live-record commit'
    }
    $sizes = @()
    foreach ($path in $changed) {
        $size = [long](Invoke-Git cat-file -s "$($tree):$path")
        if ($size -gt 100MB) { throw "$path exceeds the GitHub 100 MiB limit" }
        $sizes += $size
    }
    $commit = Invoke-Git commit-tree $tree -p $parent -m "Add live market records for $date"
    $summary = "$($changed -join ', ') ($([long]($sizes | Measure-Object -Sum).Sum) bytes)"
    if ($DryRun) {
        Invoke-Git push --dry-run origin "$($commit):refs/heads/main"
        Write-RunLog "Dry run verified $summary"
    } else {
        Invoke-Git push origin "$($commit):refs/heads/main"
        Write-RunLog "Pushed ${commit}: $summary"
    }
    if ($missingFills) { Write-RunLog "ERROR confirmed fills CSV missing; partial upload only"; exit 1 }
} catch {
    Write-RunLog "ERROR $($_.Exception.Message)"
    exit 1
} finally {
    Remove-Item -LiteralPath $index -ErrorAction SilentlyContinue
}
