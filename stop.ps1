$ErrorActionPreference='Stop'
$pidFile=Join-Path $PSScriptRoot '.state\server.pid'
if(Test-Path -LiteralPath $pidFile){
  $serverPid=[int](Get-Content -LiteralPath $pidFile)
  $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid"
  $expected=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
  if($proc -and $proc.ExecutablePath -eq $expected -and $proc.CommandLine -like '*litgraph*serve*'){
    Stop-Process -Id $serverPid
    Write-Output 'Stopped. Interrupted jobs can be resumed at next start.'
  }elseif($proc){throw 'PID no longer belongs to this project; no process was stopped.'}
}
