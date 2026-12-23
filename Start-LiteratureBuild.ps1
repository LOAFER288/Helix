param(
    [string]$RunId = 'expansion-a1',
    [ValidateRange(1, 120)][int]$Target = 100,
    [string]$Basis = '',
    [ValidateRange(0, 120)][int]$MaxNew = 0,
    [double]$MaxMinutes = 90,
    [ValidateRange(1, 10)][int]$MaxAttempts = 3,
    [double]$RetryDelay = 5,
    [double]$RetryMaxDelay = 60,
    [ValidateRange(1, 20)][int]$CircuitThreshold = 3,
    [double]$CircuitCooldown = 45,
    [double]$ReadTimeout = 45,
    [double]$ConnectTimeout = 10,
    [switch]$FtsOnly,
    [switch]$AllowFtsFallback,
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    . (Join-Path $PSScriptRoot 'scripts\helix_runtime.ps1')
    $manifestPath = Join-Path $PSScriptRoot "..\output\phase7.1-pilot\manifests\build-$RunId.json"
    if (-not $Basis) {
        if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
            throw "No existing manifest for run '$RunId'. Pass -Basis with the owner approval text for a new run."
        }
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $Basis = [string]$manifest.basis
        Write-Host "Resuming $RunId with the approval basis recorded in the existing manifest."
    }
    $modules = @('requests')
    if (-not $FtsOnly) { $modules += 'chromadb' }
    $pythonPath = Resolve-HelixPython -Modules $modules
    if (-not $pythonPath) {
        throw 'No Python environment with Helix build dependencies (requests, chromadb) and SQLite FTS5 was found.'
    }
    Write-Host "Python: $pythonPath"
    Write-Host "Run: $RunId  target: $Target  max-new: $MaxNew  max-minutes: $MaxMinutes  max-attempts: $MaxAttempts"
    Write-Host "Press Ctrl+C to stop; progress is checkpointed and the same command resumes."

    $arguments = @(
        '-X', 'utf8', '-m', 'literature.build', $RunId,
        '--target', "$Target", '--basis', $Basis,
        '--max-new', "$MaxNew", '--max-minutes', "$MaxMinutes",
        '--max-attempts', "$MaxAttempts", '--retry-delay', "$RetryDelay",
        '--retry-max-delay', "$RetryMaxDelay", '--circuit-threshold', "$CircuitThreshold",
        '--circuit-cooldown', "$CircuitCooldown", '--read-timeout', "$ReadTimeout",
        '--connect-timeout', "$ConnectTimeout"
    )
    if ($FtsOnly) { $arguments += '--fts-only' }
    if ($AllowFtsFallback) { $arguments += '--allow-fts-fallback' }
    if ($Quiet) { $arguments += '--quiet' }

    $env:PYTHONUTF8 = '1'
    $env:PYTHONUNBUFFERED = '1'
    $ErrorActionPreference = 'Continue'
    & $pythonPath @arguments
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -eq 0) {
        Write-Host "Literature build reached target $Target. Report: ..\output\phase7.1-pilot\manifests\build-$RunId.json"
        exit 0
    }
    if ($code -eq 2) {
        Write-Host "Literature build stopped before target $Target. Check the report and rerun the same command to resume."
        exit 2
    }
    throw "Literature build exited with code $code. See the messages above."
}
finally {
    Pop-Location
}
