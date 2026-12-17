param([Nullable[int]]$Port=$null,[switch]$Browser)
$ErrorActionPreference='Stop'
$readerPython=Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if($Browser){$readerPython=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'}
if(-not (Test-Path -LiteralPath $readerPython)){throw '请先运行 setup-reader.ps1 安装阅读器依赖。'}
$readerArguments=@('-m','litreader.desktop')
if($PSBoundParameters.ContainsKey('Port')){$readerArguments+=@('--port',"$Port")}
if($Browser){$readerArguments+='--browser'}
Start-Process -FilePath $readerPython -ArgumentList $readerArguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden

