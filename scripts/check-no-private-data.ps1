# Fail if staged (default) or tracked (-All / --all) files look like private state,
# DBs, secrets, archives, or vendored runtimes. Case-insensitive; NUL-separated,
# unquoted paths so non-ASCII names are checked too.
param([switch]$All, [Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
if ($Rest -contains '--all') { $All = $true }
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$prevEnc = [Console]::OutputEncoding
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$patterns = @(
  '(^|/)state(/|$)',
  '(^|/)\.env($|\.)(?!.*\.example$)',
  '\.(db|sqlite|sqlite3)($|[.-])[^/]*$',
  '(-journal|-wal|-shm)$',
  '\.(rar|pem|key|p12|pfx|jsonl|bundle)$',
  '(^|/)offline-memory\.js$',
  '(^|/)router\.local\.json$',
  '(^|/)(assets\.local|asset-relocation)\.json$',
  'token[^/]*\.txt$',
  '(^|/)runtime/python313(/|$)',
  '(^|/)models(/|$)',
  '(^|/)test-data(/|$)',
  'ConversationMemory-',
  '(^|/)(__pycache__|node_modules)(/|$)'
)

try {
  if ($All) { $raw = git -c core.quotepath=off ls-files -z; $mode = 'all' }
  else { $raw = git -c core.quotepath=off diff --cached --name-only -z --diff-filter=ACMR; $mode = 'staged' }
} finally { [Console]::OutputEncoding = $prevEnc }
$files = @((($raw -join '') -split "`0") | Where-Object { $_ })
if ($files.Count -eq 0) { Write-Host "check-no-private-data: no $mode files"; exit 0 }

$bad = @()
foreach ($f in $files) {
  $n = $f -replace '\\', '/'
  $hit = $false
  foreach ($p in $patterns) { if ($n -imatch $p) { $hit = $true; break } }
  if (-not $hit -and $n -imatch '\.zip$' -and $n -notmatch '^visualization/') { $hit = $true }
  if ($hit) { $bad += $f }
}

if ($bad.Count -gt 0) {
  Write-Host "ERROR: private/large/runtime paths ($mode):" -ForegroundColor Red
  $bad | Sort-Object -Unique | ForEach-Object { Write-Host "  $_" }
  Write-Host 'Remove from index with: git rm --cached -- <path>'
  exit 1
}
Write-Host "check-no-private-data: ok ($mode, $($files.Count) files)"
exit 0
