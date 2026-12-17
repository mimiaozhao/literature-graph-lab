param([string]$Python)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
if(-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')){
  if (-not $Python -and (Get-Command py -ErrorAction SilentlyContinue)) {
    $Python = & py -3.12 -c 'import sys; print(sys.executable)' 2>$null
  }
  if (-not $Python) { $Python = 'python' }
  & $Python -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))'
  if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 x64 or pass -Python with its full path.' }
  & $Python -m venv .venv
  if($LASTEXITCODE -ne 0){throw 'venv failed'}
}
& '.\.venv\Scripts\python.exe' -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))'
if($LASTEXITCODE -ne 0){throw 'The existing virtual environment requires Python 3.12.'}
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.lock.txt
if($LASTEXITCODE -ne 0){throw 'Dependency install failed'}
$metadataHash = (Get-FileHash -LiteralPath 'pyproject.toml' -Algorithm SHA256).Hash
$marker = '.venv\litgraph-editable.sha256'
if (-not (Test-Path -LiteralPath $marker) -or (Get-Content -LiteralPath $marker -Raw).Trim() -ne $metadataHash -or -not (Test-Path '.venv\Scripts\litgraph.exe')) {
    & '.\.venv\Scripts\python.exe' -m pip install --no-deps -e .
    if($LASTEXITCODE -ne 0){throw 'Package install failed'}
    Set-Content -LiteralPath $marker -Value $metadataHash -Encoding Ascii
}
Write-Output 'Project environment ready.'
