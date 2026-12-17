[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $SearchArgs
)

$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'Search-ImportedDialogues.py'
. (Join-Path $PSScriptRoot 'AssetPaths.ps1')
$projectPython = Get-MemoryPython (Split-Path -Parent $PSScriptRoot)
# MEMROY path bootstrap: repo root for embeddable + -m imports
$env:PYTHONPATH = (Split-Path -Parent $PSScriptRoot)
if (Test-Path -LiteralPath $projectPython -PathType Leaf) {
    $python = $projectPython
} else {
    $command = Get-Command python -ErrorAction SilentlyContinue
    if (-not $command) { throw '未找到 Python；请安装 Python 3.10+ 或配置 PATH。' }
    $python = $command.Source
}

# Forward each argument separately; this preserves Unicode query text.
& $python $scriptPath @SearchArgs
exit $LASTEXITCODE
