param([ValidateRange(1024,65535)][int]$Port = 8511)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    . (Join-Path $PSScriptRoot 'scripts\helix_runtime.ps1')
    $pythonPath = Resolve-HelixPython -Modules @('streamlit', 'plotly', 'requests', 'chromadb', 'sqlglot')
    if (-not $pythonPath) {
        throw 'No Python environment with Helix dependencies (streamlit, plotly, requests, chromadb, sqlglot) and SQLite FTS5 was found.'
    }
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
