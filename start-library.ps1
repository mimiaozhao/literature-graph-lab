param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
try {
    $libraryPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $libraryPython)) { throw 'Python environment missing. Run setup-reader.ps1 first.' }
    Push-Location -LiteralPath $PSScriptRoot
    try {
        $portArgs = @()
        if (Test-Path -LiteralPath '.state/server.json') {
            try {
                $saved = Get-Content -Raw -Encoding UTF8 '.state/server.json' | ConvertFrom-Json
            } catch {
                $saved = $null
            }
            if ($saved.requested_port -eq 8766 -and $saved.port -eq 8766) { $portArgs = @('--port','8766') }
        }
        $libraryBase = & $libraryPython -X utf8 -m litreader.desktop --ensure-only @portArgs
        if ($LASTEXITCODE -ne 0) { throw 'Library startup failed. See .state\server.stderr.log.' }
    } finally { Pop-Location }
    $libraryUrl = ([string]$libraryBase).TrimEnd('/') + '/reader/?view=library'
    if ($NoBrowser) { Write-Output $libraryUrl } else { Start-Process -FilePath $libraryUrl }
} catch {
    if (-not $NoBrowser) {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Literature Library', 'OK', 'Error') | Out-Null
    }
    Write-Error $_
    exit 1
}
