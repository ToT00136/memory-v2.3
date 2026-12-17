param([string]$Config, [int]$Port = 0)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'AssetPaths.ps1')
$Python = Get-MemoryPython $Root
if (-not (Test-Path -LiteralPath $Python)) { throw 'Missing runtime\python313\python.exe' }
if ($Port -lt 0 -or $Port -gt 65535) { throw 'Port must be 0-65535' }
$Scratch = Join-Path $Root 'runtime\test-data'
New-Item -ItemType Directory -Path $Scratch -Force | Out-Null
$Run = 'model-manager-' + [Guid]::NewGuid().ToString('N')
$Ready = Join-Path $Scratch ($Run + '.json')
$OutputLog = Join-Path $Scratch ($Run + '.log')
$ErrorLog = Join-Path $Scratch ($Run + '.error.log')
$Arguments = @(('"' + (Join-Path $Root 'scripts\bootstrap.py') + '"'), 'services.model_router', '--port', "$Port", '--ready-file', ('"' + $Ready + '"'))
if ($Config) {
  $Target = (Resolve-Path -LiteralPath $Config).Path
  if (-not $Target.StartsWith($Root + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Configuration must be inside this checkout' }
  if (($Target -split '[\\/]') -contains 'state') { throw 'Use an explicit Router configuration outside state' }
  $Arguments += @('--config', ('"' + $Target + '"'), '--state-dir', ('"' + (Join-Path $Root 'runtime\model-router') + '"'))
} else { $Arguments += '--demo' }
$Process = Start-Process -FilePath $Python -ArgumentList $Arguments -WorkingDirectory $Root -WindowStyle Hidden -PassThru -RedirectStandardOutput $OutputLog -RedirectStandardError $ErrorLog
for ($Attempt = 0; $Attempt -lt 100; $Attempt++) {
  if (Test-Path -LiteralPath $Ready) {
    $Info = Get-Content -LiteralPath $Ready -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Info.pid -ne $Process.Id) { throw 'Unexpected startup receipt' }
    Write-Output "Model manager PID=$($Process.Id) $($Info.url)"
    if ($Info.demo) { Write-Output 'Synthetic demo only; no provider calls and no real configuration changes.' }
    Start-Process $Info.url
    Write-Output "Close this instance with: Stop-Process -Id $($Process.Id)"
    return
  }
  if ($Process.HasExited) { Get-Content -LiteralPath $ErrorLog -Encoding UTF8; throw 'Model manager did not start' }
  Start-Sleep -Milliseconds 100
}
throw "Startup is taking longer than expected. Check $OutputLog and $ErrorLog. PID=$($Process.Id)"
