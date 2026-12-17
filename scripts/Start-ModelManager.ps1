param([int]$Port = 0, [switch]$ResetConfig, [switch]$CopyToken, [switch]$ShowToken, [switch]$NoClipboard)
# Real (non-demo) model manager: local config file, administrator token, write-back on save.
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'AssetPaths.ps1')
$Python = Get-MemoryPython $Root
if (-not (Test-Path -LiteralPath $Python)) { throw 'Missing runtime\python313\python.exe' }
if ($Port -lt 0 -or $Port -gt 65535) { throw 'Port must be 0-65535' }

$StateDir = Join-Path $Root 'runtime\model-manager'
$Config = Join-Path $StateDir 'router.json'
$TokenFile = Join-Path $StateDir 'admin.token'
$Template = Join-Path $Root 'examples\router.local.json'
if (-not (Test-Path -LiteralPath $Template)) { $Template = Join-Path $Root 'examples\router.example.json' }
New-Item -ItemType Directory -Path $StateDir -Force | Out-Null

if ($ResetConfig -or -not (Test-Path -LiteralPath $Config)) {
  if (-not (Test-Path -LiteralPath $Template)) { throw 'Missing distributable Router example configuration' }
  $Temporary = $Config + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
  try {
    Copy-Item -LiteralPath $Template -Destination $Temporary
    if (Test-Path -LiteralPath $Config) {
      $Backup = $Config + '.' + [Guid]::NewGuid().ToString('N') + '.bak'
      [IO.File]::Replace($Temporary, $Config, $Backup)
      Write-Output "Previous configuration kept as $(Split-Path -Leaf $Backup)"
    } else { [IO.File]::Move($Temporary, $Config) }
  } finally {
    if (Test-Path -LiteralPath $Temporary) { Remove-Item -LiteralPath $Temporary }
  }
  Write-Output 'Prepared runtime\model-manager\router.json from an explicit local or distributable example'
}

if (Test-Path -LiteralPath $TokenFile) {
  $AdminToken = (Get-Content -LiteralPath $TokenFile -Raw -Encoding UTF8).Trim()
} else {
  $bytes = New-Object byte[] 32
  $Random = [Security.Cryptography.RandomNumberGenerator]::Create()
  try { $Random.GetBytes($bytes) } finally { $Random.Dispose() }
  $AdminToken = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
  $Temporary = $TokenFile + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
  try {
    [IO.File]::WriteAllText($Temporary, $AdminToken, [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($Temporary, $TokenFile)
  } finally {
    if (Test-Path -LiteralPath $Temporary) { Remove-Item -LiteralPath $Temporary }
  }
  Write-Output 'Created runtime\model-manager\admin.token'
}
if (-not $AdminToken) { throw 'The administrator token file is empty' }

# Only the credential reference reaches the config file; the value lives in this process.
$env:MODEL_ROUTER_ADMIN_TOKEN = $AdminToken

Write-Output ''
Write-Output 'Administrator token file: runtime\model-manager\admin.token'
Write-Output 'Use -ShowToken or -CopyToken explicitly to reveal/copy it for the connection dialog.'
if ($ShowToken) { Write-Output ('  ' + $AdminToken) }
if ($CopyToken -and -not $NoClipboard) {
  try { Set-Clipboard -Value $AdminToken; Write-Output '  copied to the clipboard' } catch { }
}
Write-Output ''
Write-Output 'Provider keys stay in the environment: OPENAI_API_KEY, LOCAL_MODEL_KEY.'
Write-Output 'Saving in the page rewrites runtime\model-manager\router.json.'
Write-Output ''
& (Join-Path $PSScriptRoot 'Open-ModelManager.ps1') -Config $Config -Port $Port
