param([string]$Python)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
function Find-LibraryPython {
    $candidates = @()
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        try {
            $found = & py.exe -3.12 -c 'import sys; print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0) { $candidates += $found }
        } catch { }
    }
    $candidates += @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:ProgramFiles 'Python312\python.exe'),
        (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe')
    )
    $candidates += (Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue).Source
    foreach ($candidate in $candidates) {
        if (-not $candidate -or $candidate -like '*\WindowsApps\python.exe') { continue }
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            & $candidate -c 'import sys; sys.exit(sys.version_info[:2] != (3,12) or sys.maxsize <= 2**32)'
            if ($LASTEXITCODE -eq 0) { return $candidate }
        }
    }
    throw 'Install Python 3.12 x64, then run deploy.ps1 again or specify -Python with its full path.'
}
if(-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')){
  if (-not $Python) { $Python = Find-LibraryPython }
  & $Python -c 'import sys; sys.exit(sys.version_info[:2] != (3,12) or sys.maxsize <= 2**32)'
  if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 x64 or pass -Python with its full path.' }
  & $Python -m venv .venv
  if($LASTEXITCODE -ne 0){throw 'venv failed'}
}
& '.\.venv\Scripts\python.exe' -c 'import sys; sys.exit(sys.version_info[:2] != (3,12) or sys.maxsize <= 2**32)'
if($LASTEXITCODE -ne 0){throw 'This environment requires Python 3.12 x64. Rename .venv and run deploy.ps1 again.'}
& '.\.venv\Scripts\python.exe' -m pip install --disable-pip-version-check -r requirements.lock.txt
if($LASTEXITCODE -ne 0){throw 'Dependency install failed'}
$metadataHash = (Get-FileHash -LiteralPath 'pyproject.toml' -Algorithm SHA256).Hash
$marker = '.venv\litgraph-editable.sha256'
if (-not (Test-Path -LiteralPath $marker) -or (Get-Content -LiteralPath $marker -Raw).Trim() -ne $metadataHash -or -not (Test-Path '.venv\Scripts\litgraph.exe')) {
    & '.\.venv\Scripts\python.exe' -m pip install --disable-pip-version-check --no-deps -e .
    if($LASTEXITCODE -ne 0){throw 'Package install failed'}
    Set-Content -LiteralPath $marker -Value $metadataHash -Encoding Ascii
}
Write-Output 'Project environment ready.'
