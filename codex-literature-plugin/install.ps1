param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$python = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run deploy.ps1 at the release root first.' }
$flags = @()
if (-not $CheckOnly) { $flags += '--install' }
& $python -X utf8 -B (Join-Path $PSScriptRoot 'manager.py') @flags
exit $LASTEXITCODE
