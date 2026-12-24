param([ValidateRange(1024,65535)][int]$Port = 8513)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    . (Join-Path $PSScriptRoot 'scripts\helix_runtime.ps1')
    $pythonPath = Resolve-HelixPython -Modules @('streamlit', 'plotly', 'requests', 'chromadb', 'sqlglot', 'pymupdf', 'openpyxl')
    if (-not $pythonPath) {
        throw 'No Python environment with Helix + Milestone B dependencies was found.'
    }
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    try { $listener.Start() }
    catch { throw "Port $Port is unavailable. Try -Port 8514 or stop the existing server." }
    finally { $listener.Stop() }

    $env:HELIX_MILESTONE_B_UI = '1'
    $env:HELIX_B_PORT = "$Port"
    $env:PYTHONUTF8 = '1'
    Write-Host "Python $pythonPath"
    Write-Host "Helix Milestone B http://127.0.0.1:$Port"
    & $pythonPath -m nucleic.owner_web
    if ($LASTEXITCODE -ne 0) { throw "Helix Milestone B exited with code $LASTEXITCODE." }
}
finally {
    Pop-Location
}
