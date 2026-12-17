param([switch]$SkipModels)
$ErrorActionPreference='Stop'
$readerPython=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if(-not (Test-Path -LiteralPath $readerPython)){throw '请先运行 setup.ps1 建立原项目环境。'}
Push-Location $PSScriptRoot
try {
  & $readerPython -m pip install -r requirements-reader.lock.txt
  if($LASTEXITCODE -ne 0){throw '阅读器锁定依赖安装失败。'}
  & $readerPython -m pip install -e '.[desktop,translation]' --no-deps
  if($LASTEXITCODE -ne 0){throw '阅读器依赖安装失败。'}
  if(-not $SkipModels){
    & $readerPython -c 'from pathlib import Path; from litreader.translation import TranslationService; s=TranslationService(Path.cwd()); print(s.install_models()); s.close()'
    if($LASTEXITCODE -ne 0){throw '离线翻译模型安装失败，可在设置中重试。'}
  }
} finally { Pop-Location }

