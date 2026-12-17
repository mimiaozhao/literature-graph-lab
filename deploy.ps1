param([switch]$Check, [string]$Python)
$ErrorActionPreference = 'Stop'
function Read-LocalJson([string]$Url) {
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = 30000
    $response = $request.GetResponse()
    try {
        $reader = New-Object System.IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not $Check) {
        & (Join-Path $PSScriptRoot 'setup.ps1') -Python $Python | Out-Host
        if (-not (Test-Path -LiteralPath 'config.local.json')) {
            $config = @{reading=@{lexical_only=$true;python_executable='.venv/Scripts/python.exe'}}
            $config | ConvertTo-Json | Out-File -FilePath config.local.json -Encoding utf8 -NoClobber
        }
        & '.\.venv\Scripts\python.exe' -X utf8 -m litreader.desktop --ensure-only | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Service startup failed. Inspect .state/server.stderr.log.' }
    }
    $health = [ordered]@{library=@{ready=$false}; zotero=@{ready=$false}; codex=@{ready=$false}; url=$null}
    try {
        $state = Get-Content -Raw -Encoding UTF8 -LiteralPath '.state/server.json' | ConvertFrom-Json
        $base = 'http://127.0.0.1:' + [int]$state.port
        $info = Read-LocalJson "$base/api/v1/health"
        if ($info.status -ne 'ok' -or [IO.Path]::GetFullPath($info.root) -ne [IO.Path]::GetFullPath($PSScriptRoot)) { throw 'Unexpected project instance' }
        $schema = Read-LocalJson "$base/openapi.json"
        if (-not $schema.paths.'/api/v1/reader/zotero/read') { throw 'Restart this project service to load the new release.' }
        $health.library = @{ready=$true}
        $health.url = "$base/reader/?view=library"
    } catch { $health.library.message = $_.Exception.Message }
    try {
        $null = Read-LocalJson 'http://127.0.0.1:23119/api/users/0/items/top?limit=1'
        $health.zotero = @{ready=$true}
    } catch { $health.zotero.message = 'Open Zotero, enable the local API in Advanced settings, then run -Check again.' }
    if ($health.library.ready) {
        try {
            $status = Read-LocalJson "$base/api/v1/reader/codex/status"
            $health.codex = @{ready=[bool]$status.ready;installed=$status.installed;logged_in=$status.logged_in;model=$status.model}
            if (-not $status.ready) { $health.codex.message = 'Install Codex CLI, complete codex login, then run -Check.' }
        } catch { $health.codex.message = $_.Exception.Message }
    } else { $health.codex.message = 'Executor cannot be checked until the library is running.' }
    $health | ConvertTo-Json -Depth 4
    if (-not $health.library.ready) { exit 1 }
    if (-not ($health.codex.ready -and $health.zotero.ready)) { exit 2 }
} catch {
    @{library=@{ready=$false;message=$_.Exception.Message};url=$null;zotero=@{ready=$null};codex=@{ready=$null}} | ConvertTo-Json -Depth 4
    exit 1
} finally { Pop-Location }
exit 0
