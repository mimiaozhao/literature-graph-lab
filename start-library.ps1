param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
try {
    $libraryPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $libraryPython)) { throw 'Run deploy.ps1 first to set up the library.' }
    Push-Location -LiteralPath $PSScriptRoot
    try {
        $libraryBase = & $libraryPython -X utf8 -m litreader.desktop --ensure-only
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
