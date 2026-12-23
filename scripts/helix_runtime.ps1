# Shared Helix Python resolver. Dot-source from the repository root scripts.
function Test-HelixPython {
    param([string]$Path, [string[]]$Modules = @())

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $list = @('sys', 'sqlite3') + $Modules
    $code = 'import ' + ($list -join ', ') + '; assert sys.version_info >= (3, 10); sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")'
    $ErrorActionPreference = 'Continue'
    $code | & $Path - 2>$null | Out-Null
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = 'Stop'
    return $ok
}

function Resolve-HelixPython {
    param([string[]]$Modules = @())

    $root = Split-Path -Parent $PSScriptRoot
    $candidates = @()
    if ($env:HELIX_PYTHON) { $candidates += $env:HELIX_PYTHON }
    $candidates += (Join-Path $root '.venv\Scripts\python.exe')
    $candidates += (Join-Path $root '..\output\phase6-supplement-e518b0b\venv\Scripts\python.exe')
    $candidates += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        ForEach-Object Source | Where-Object { $_ -notlike '*\WindowsApps\*' })
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (-not $candidate) { continue }
        if (Test-HelixPython -Path $candidate -Modules $Modules) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    return $null
}
