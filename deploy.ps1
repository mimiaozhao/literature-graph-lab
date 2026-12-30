param([switch]$Check, [string]$Python, [switch]$SkipPlugin)
$ErrorActionPreference = 'Stop'
function Read-LocalJson([string]$Url) {
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = 60000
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
    $health = [ordered]@{library=@{ready=$false}; zotero=@{ready=$false}; codex=@{ready=$false}; plugin=@{ready=$false}; browser=@{ready=$null}; url=$null}
    try {
        if (-not (Test-Path -LiteralPath '.state/server.json')) { throw 'Run deploy.ps1 without -Check to install and start the library.' }
        $state = Get-Content -Raw -Encoding UTF8 -LiteralPath '.state/server.json' | ConvertFrom-Json
        $base = 'http://127.0.0.1:' + [int]$state.port
        $info = Read-LocalJson "$base/api/v1/health"
        if ($info.status -ne 'ok' -or [IO.Path]::GetFullPath($info.root) -ne [IO.Path]::GetFullPath($PSScriptRoot)) { throw 'Unexpected project instance' }
        $schema = Read-LocalJson "$base/openapi.json"
        if (-not $schema.paths.'/api/v1/imports/zotero/status' -or -not $schema.paths.'/api/v1/browser/options' -or
            -not $schema.paths.'/api/v1/browser/open-regular' -or -not $schema.paths.'/api/v1/reader/interrupted' -or -not $schema.paths.'/api/v1/reader/expansions/{sid}/manual-pdf') {
            throw 'This project is running an older version. Run stop.ps1 after pending jobs finish, then deploy.ps1.'
        }
        $expected = (Select-String -LiteralPath 'pyproject.toml' -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1).Matches[0].Groups[1].Value
        if (-not $expected -or $info.version -ne $expected) { throw 'The running version differs from this package. Wait for active tasks to finish, then run stop.ps1 and deploy.ps1.' }
        $papers = Read-LocalJson "$base/api/v1/reader/library?limit=1"
        $history = Read-LocalJson "$base/api/v1/reader/expansions"
        $map = Read-LocalJson "$base/api/v1/reader/knowledge/corpus-tree?summary=true"
        $health.library = @{ready=$true; version=$info.version; papers=$papers.total; history=@($history.sessions).Count; map_available=($null -ne $map.snapshot); free_gb=[math]::Round(([IO.DriveInfo]::new([IO.Path]::GetPathRoot($PSScriptRoot))).AvailableFreeSpace / 1GB, 2)}
        if ($health.library.free_gb -lt 2) { $health.library.warning='Free up disk space before preparing reading packages. Restart the service with at least 2 GiB free.' }
        $health.url = "$base/reader/?view=library"
    } catch { $health.library.message = $_.Exception.Message }
    if ($health.library.ready) {
        try {
            $source = Read-LocalJson "$base/api/v1/imports/zotero/status"
            $health.zotero = @{ready=[bool]$source.ready; code=$source.code; linked_count=$source.linked_count}
            if (-not $source.ready) {
                $health.zotero.message = switch ($source.code) {
                    'api_disabled' {'Enable the local API in Zotero Settings > Advanced, then run -Check.'}
                    'timeout' {'Wait for Zotero to finish starting or syncing, then run -Check.'}
                    default {'Open Zotero and check its local API on port 23119, then run -Check.'}
                }
            }
        } catch { $health.zotero.message = $_.Exception.Message }
        try {
            $options = Read-LocalJson "$base/api/v1/browser/options"
            $installed = @($options.browsers | Where-Object { $_.available } | ForEach-Object { $_.id })
            $state = Read-LocalJson "$base/api/v1/browser/status"
            $health.browser = @{ready=[bool]$state.daily; mode='regular'; selected=$state.browser; options=$installed; serial=$true; manual_verification=$true}
            $health.browser.message = 'Uses the regular browser and checks newly downloaded PDFs. Sign-in and verification require the user.'
        } catch { $health.browser.message = $_.Exception.Message }
        try {
            $status = Read-LocalJson "$base/api/v1/reader/codex/status"
            $health.codex = @{ready=[bool]$status.ready;installed=$status.installed;logged_in=$status.logged_in;model=$status.model}
            if (-not $status.installed) { $health.codex.message = 'Install Codex CLI and restart the service, then run -Check.' }
            elseif (-not $status.ready) { $health.codex.message = 'Complete codex login with your account, then run -Check.' }
        } catch { $health.codex.message = $_.Exception.Message }
        if ($SkipPlugin) {
            $health.plugin = @{ready=$null; skipped=$true}
        } else {
            try {
                $pluginArgs = @()
                if (-not $Check) { $pluginArgs += '--install' }
                $raw = & '.\.venv\Scripts\python.exe' -X utf8 -B '.\codex-literature-plugin\manager.py' @pluginArgs
                $health.plugin = ($raw -join [Environment]::NewLine) | ConvertFrom-Json
                if ($null -eq $health.plugin) { throw 'Plugin check returned no result.' }
            } catch { $health.plugin = @{ready=$false;message=$_.Exception.Message} }
        }
    } else { $health.codex.message = 'Executor cannot be checked until the library is running.' }
    $health | ConvertTo-Json -Depth 4
    if (-not $health.library.ready) { exit 1 }
    if (-not ($health.codex.ready -and $health.zotero.ready -and ($SkipPlugin -or $health.plugin.ready))) { exit 2 }
} catch {
    @{library=@{ready=$false;message=$_.Exception.Message};url=$null;zotero=@{ready=$null};codex=@{ready=$null};plugin=@{ready=$false}} | ConvertTo-Json -Depth 4
    exit 1
} finally { Pop-Location }
exit 0
