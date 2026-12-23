param([ValidateRange(1024,65535)][int]$Port = 8511)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $candidates = @(
        (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
        (Join-Path $PSScriptRoot '..\output\phase6-supplement-e518b0b\venv\Scripts\python.exe')
    )
    $candidates += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        ForEach-Object Source | Where-Object { $_ -notlike '*\WindowsApps\*' })
    $pythonPath = $null
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $ErrorActionPreference = 'Continue'
        'import sys, sqlite3, streamlit, plotly, requests, chromadb, sqlglot; assert sys.version_info >= (3, 10); sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")' | & $candidate - 2>$null
        $ErrorActionPreference = 'Stop'
        if ($LASTEXITCODE -eq 0) { $pythonPath = $candidate; break }
    }
    if (-not $pythonPath) { throw 'No Python environment with Helix dependencies and SQLite FTS5 was found.' }
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    try { $listener.Start() }
    catch { throw "Port $Port is unavailable. Try -Port 8512 or stop the existing server." }
    finally { $listener.Stop() }

    Write-Host "Python $pythonPath"
    Write-Host "Helix http://127.0.0.1:$Port"
    $env:PYTHONUTF8 = '1'
    & $pythonPath -m literature.owner_web --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Helix exited with code $LASTEXITCODE. See the startup error above." }
}
finally {
    Pop-Location
}
