$ErrorActionPreference = "Stop"

$entryPoint = Join-Path $PSScriptRoot "main.py"
$localPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$sharedPython = Join-Path $PSScriptRoot "..\day01-fastapi\.venv\Scripts\python.exe"

Write-Host "RefractoryIQ · 工业耐材跨境 B2B 询盘 & HITL 核价工作台"
Write-Host "http://127.0.0.1:8000"

Push-Location -LiteralPath $PSScriptRoot
try {
    if (Test-Path -LiteralPath $localPython -PathType Leaf) {
        & $localPython $entryPoint
    } elseif (Test-Path -LiteralPath $sharedPython -PathType Leaf) {
        & $sharedPython $entryPoint
    } else {
        & uv run python $entryPoint
    }
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $exitCode
