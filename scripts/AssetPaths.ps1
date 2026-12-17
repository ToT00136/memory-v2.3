function Get-MemoryPython([string]$Root) {
  if ($env:MEMORY_PYTHON) { return [IO.Path]::GetFullPath($env:MEMORY_PYTHON) }
  $Pointer = Join-Path $Root 'assets.local.json'
  if (Test-Path -LiteralPath $Pointer) {
    $Assets = Get-Content -LiteralPath $Pointer -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Assets.format -ne 1 -or -not [IO.Path]::IsPathRooted($Assets.python)) { throw 'Invalid local asset pointer' }
    return $Assets.python
  }
  return Join-Path $Root 'runtime\python313\python.exe'
}
