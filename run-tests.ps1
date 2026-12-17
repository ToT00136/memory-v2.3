param([switch]$PythonOnly)
# One checkout-local offline test entry; logs and temporary files stay together.
$ErrorActionPreference = 'Stop'
$RepoRoot = [IO.Path]::GetFullPath($PSScriptRoot)
Set-Location -LiteralPath $RepoRoot
$Scratch = Join-Path $RepoRoot 'runtime\test-data'
New-Item -ItemType Directory -Path $Scratch -Force | Out-Null
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:TMP = $Scratch
$env:TEMP = $Scratch
$env:TMPDIR = $Scratch
$env:PYTHONIOENCODING = 'utf-8'
. (Join-Path $RepoRoot 'scripts\AssetPaths.ps1')
$Python = Get-MemoryPython $RepoRoot
if (-not (Test-Path -LiteralPath $Python)) { $Python = (Get-Command python -ErrorAction Stop).Source }
$oldEncoding = [Console]::OutputEncoding
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
try {
  $ErrorActionPreference = 'Continue'
  & $Python -m unittest discover -s tests 2>&1 | ForEach-Object { Write-Host "$_"; "$_" } | Out-File -LiteralPath (Join-Path $Scratch 'python-full.log') -Encoding UTF8
  $pythonExit = $LASTEXITCODE
  $nodeExit = 0
  if (-not $PythonOnly) {
    $Node = (Get-Command node -ErrorAction Stop).Source
    & $Node --test --test-concurrency=1 (Join-Path $RepoRoot 'tests\*.test.mjs') 2>&1 | ForEach-Object { Write-Host "$_"; "$_" } | Out-File -LiteralPath (Join-Path $Scratch 'node-full.log') -Encoding UTF8
    $nodeExit = $LASTEXITCODE
  }
} finally {
  [Console]::OutputEncoding = $oldEncoding
}
Write-Output "Python exit=$pythonExit; Node exit=$nodeExit; logs=$Scratch"
exit ([Math]::Max($pythonExit, $nodeExit))
